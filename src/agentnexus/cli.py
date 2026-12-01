"""`agentnexus` komut satırı arayüzü."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from agentnexus import __version__
from agentnexus import metrics
from agentnexus.cli_runtime import (
    add_project_parsers,
    add_runtime_parsers,
    add_user_parsers,
    cmd_approval,
    cmd_sandbox_settings,
    cmd_agents_json,
    cmd_config,
    cmd_memory,
    cmd_detect,
    cmd_extensions,
    cmd_hook,
    cmd_models,
    cmd_orchestrator,
)
from agentnexus.cli_flow import add_flow_parsers, cmd_brief, cmd_integrate, cmd_workspace
from agentnexus.cli_learn import add_learn_parser, cmd_learn
from agentnexus.cli_state import add_state_parser, cmd_state
from agentnexus.cli_tasks import add_task_parser, cmd_task
from agentnexus.doctor import FAIL, inspect_target, memory_health, run_checks
from agentnexus.installer import (
    CONFLICT,
    CREATE,
    MISSING,
    PRESERVE,
    REMOVE,
    REMOVE_STALE,
    UNCHANGED,
    UPDATE,
    InstallError,
    Plan,
    apply_plan,
    plan_install,
    plan_uninstall,
)
from agentnexus.manifest import ManifestError, load_manifest
from agentnexus.memory import ConfigError, init_project, load_config
from agentnexus.profiles import DEFAULT_PROFILE, PROFILE_NAMES, ProfileError, parse_override, resolve_models
from agentnexus.providers import (
    DEFAULT_PROVIDER,
    UnsupportedProviderError,
    available_providers,
    get_provider,
)

EXIT_OK, EXIT_ERROR, EXIT_CONFLICT = 0, 1, 2

_SYMBOLS = {
    CREATE: "+",
    UPDATE: "~",
    UNCHANGED: "=",
    CONFLICT: "!",
    PRESERVE: "*",
    REMOVE: "-",
    REMOVE_STALE: "-",
    MISSING: "?",
}


def _add_target_args(p: argparse.ArgumentParser, scope_default: str | None = "user") -> None:
    p.add_argument(
        "--provider",
        default=DEFAULT_PROVIDER,
        help=f"provider adapter (available: {', '.join(available_providers())})",
    )
    p.add_argument(
        "--scope",
        choices=("user", "project"),
        default=scope_default,
        help="user config dir (~/.claude) or <project>/.claude"
        + ("" if scope_default else "; default: inspect both"),
    )
    p.add_argument("--project-dir", type=Path, default=Path.cwd(), help="project directory (default: cwd)")
    p.add_argument(
        "--claude-dir",
        type=Path,
        default=None,
        help="explicit target directory; overrides --scope and CLAUDE_CONFIG_DIR",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentnexus",
        description="Install specialist agents, workflow skills and per-project memory for AI coding tools.",
    )
    parser.add_argument("--version", action="version", version=f"agentnexus {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create .agentnexus/ project memory (never overwrites)")
    p_init.add_argument("--project-dir", type=Path, default=Path.cwd())
    p_init.add_argument("--profile", choices=PROFILE_NAMES, default=DEFAULT_PROFILE)
    p_init.add_argument("--dry-run", action="store_true", help="show what would be created")
    p_init.add_argument("--allow-temporary", action="store_true",
                        help="initialise even inside a temporary scratch workspace of the Claude desktop app "
                             "(only after the user chose to keep the project there)")
    p_init.add_argument("--git", action="store_true",
                        help="also create a git repository if there is none, so each task can get its own "
                             "isolated workspace (an empty directory gets an empty first commit)")

    p_install = sub.add_parser("install", help="install namespaced agents and skills")
    _add_target_args(p_install)
    p_install.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="model profile (default: project config, else balanced)",
    )
    p_install.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="ROLE=MODEL",
        help="override the model for one role, e.g. --model developer=opus (repeatable)",
    )
    p_install.add_argument("--dry-run", action="store_true", help="show the plan; write nothing")

    p_uninstall = sub.add_parser("uninstall", help="remove files installed by AgentNexus")
    _add_target_args(p_uninstall)
    p_uninstall.add_argument("--dry-run", action="store_true", help="show the plan; delete nothing")

    p_doctor = sub.add_parser("doctor", help="check environment, installations and project memory health")
    _add_target_args(p_doctor, scope_default=None)
    p_doctor.add_argument("--no-detect", action="store_true", help="skip running 'claude --version'")
    p_doctor.add_argument("--json", action="store_true", help="machine-readable output")

    p_status = sub.add_parser("status", help="show user/project installations and project memory status")
    _add_target_args(p_status, scope_default=None)
    p_status.add_argument("--json", action="store_true", help="machine-readable output")

    add_task_parser(sub)
    add_state_parser(sub)
    add_flow_parsers(sub)
    add_learn_parser(sub)
    add_runtime_parsers(sub)
    add_project_parsers(sub)
    add_user_parsers(sub)

    p_metrics = sub.add_parser("metrics", help="local execution metrics (never estimated)")
    msub = p_metrics.add_subparsers(dest="metrics_command", required=True)
    p = msub.add_parser("summary", help="agent invocations, models, tokens and task durations")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--json", action="store_true")
    p = msub.add_parser("invocation", help="record an agent invocation (reported; no model/token data)")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--agent", required=True)
    p.add_argument("--task", default=None)
    p.add_argument("--duration-s", type=float, default=None)
    p.add_argument("--session", default=None)
    p = msub.add_parser("import-session", help="import nexus-* subagent model/token usage from a Claude Code session")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--session-dir", type=Path, help="<claude-dir>/projects/<project>/<session-id>")
    g.add_argument("--session-id", help="locate the session under <claude-dir>/projects")
    p.add_argument("--claude-dir", type=Path, default=None, help="default: $CLAUDE_CONFIG_DIR or ~/.claude")
    p.add_argument("--all-agents", action="store_true", help="also import non-AgentNexus subagents")
    p.add_argument("--include-unfinished", action="store_true",
                   help="also import subagents that never finished (interrupted session); marked partial")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _no_abbreviations(parser)
    return parser


def _no_abbreviations(parser: argparse.ArgumentParser) -> None:
    """`--appl`, `--sour` gibi kısaltmalar kabul edilmez.

    Koruyucu hook'lar seçenekleri TAM adlarıyla arar (`--apply`, `--project-dir`, `--source` …);
    argparse'ın önek eşleştirmesi bu denetimleri atlatmanın yolu olurdu.
    """
    parser.allow_abbrev = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                _no_abbreviations(child)


def _print_plan(plan: Plan, dry_run: bool) -> None:
    verb = "Would" if dry_run else "Did"
    print(f"{plan.operation.capitalize()} plan for {plan.target_dir}" + (" (dry run)" if dry_run else ""))
    if plan.profile:
        print(f"  profile: {plan.profile}")
    for action in plan.actions:
        line = f"  {_SYMBOLS.get(action.kind, ' ')} {action.kind:<12} {action.relpath}"
        if action.reason:
            line += f"  ({action.reason})"
        print(line)
    counts = plan.counts()
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"
    print(f"{verb}: {summary}")


def _target(args: argparse.Namespace):
    adapter = get_provider(args.provider)
    target = adapter.resolve_target_dir(args.scope or "user", args.project_dir, args.claude_dir)
    return adapter, target


def _targets(args: argparse.Namespace):
    """status/doctor için incelenecek hedefler: açık dizin, tek kapsam ya da ikisi birden."""
    adapter = get_provider(args.provider)
    if args.claude_dir is not None:
        return adapter, [("explicit", adapter.resolve_target_dir("user", args.project_dir, args.claude_dir))]
    if args.scope:
        return adapter, [(args.scope, adapter.resolve_target_dir(args.scope, args.project_dir, None))]
    user = adapter.resolve_target_dir("user", args.project_dir, None)
    project = adapter.resolve_target_dir("project", args.project_dir, None)
    if user.resolve() == project.resolve():
        return adapter, [("user", user)]
    return adapter, [("user", user), ("project", project)]


def cmd_init(args: argparse.Namespace) -> int:
    from agentnexus.detect import temporary_workspace
    from agentnexus.memory import memory_root
    temp = temporary_workspace(Path(args.project_dir))
    if temp and temp["kind"] == "desktop-scratch" and not args.allow_temporary \
            and not memory_root(Path(args.project_dir)).is_dir():
        # Sessizce kalıcı bir proje kurulmaz: kullanıcı riski görüp karar vermelidir.
        print(f"agentnexus: {Path(args.project_dir).resolve()}\n  {temp['reason']}.\n"
              "  Nothing was created. Ask the user to choose:\n"
              "  (a) a permanent project directory — open that folder in Claude and run /nexus there, or\n"
              "  (b) keep the project here anyway: agentnexus init --allow-temporary [--git]", file=sys.stderr)
        return EXIT_ERROR
    result = init_project(args.project_dir, args.profile, dry_run=args.dry_run)
    prefix = "would create" if args.dry_run else "created"
    for path in result.created:
        print(f"  + {prefix}: {path}")
    for path in result.existing:
        print(f"  = exists (kept): {path}")
    print(f"{len(result.created)} {prefix}, {len(result.existing)} already present.")
    if temp:
        print(f"warning: {temp['reason']}.")
    if args.git and not args.dry_run:
        _init_git(Path(args.project_dir))
    return EXIT_OK


def _init_git(project: Path) -> None:
    """Depo yoksa oluşturur. Kullanıcı dosyası yoksa boş bir ilk commit atar ve doğrulanmış
    işin doğrudan dizine uygulanmasını açar (korunacak kullanıcı işi yoktur). Kullanıcı
    dosyalarını AgentNexus kendiliğinden commit ETMEZ."""
    import json as _json

    from agentnexus import workspace
    from agentnexus.memory import CONFIG_FILENAME, MEMORY_DIRNAME
    if not workspace.available():
        print("git: not installed — tasks will work directly in the project directory")
        return
    created = False
    if not (project / ".git").exists():
        workspace.git(project, "init", "-q", "-b", "main")
        created = True
        print("git: repository created (branch main)")
    if workspace.git(project, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0:
        return
    user_files = [p for p in project.iterdir() if p.name not in (".git", MEMORY_DIRNAME)]
    if user_files:
        print("git: the repository has no commit yet and the directory contains files — commit them yourself to "
              "enable isolated task workspaces (AgentNexus does not commit your files for you)")
        return
    workspace.git(project, "commit", "-q", "--allow-empty", "--no-verify", "-m",
                  "Initial commit (created by AgentNexus)")
    print("git: empty first commit created")
    if created:
        path = project / MEMORY_DIRNAME / CONFIG_FILENAME
        raw = _json.loads(path.read_text(encoding="utf-8"))
        raw.setdefault("integration", {})["apply"] = "auto"
        path.write_text(_json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        print("integration.apply = auto (new repository: verified work is applied to the directory right away)")


def cmd_install(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    cfg = load_config(args.project_dir) or {}
    profile = args.profile or cfg.get("profile") or DEFAULT_PROFILE
    overrides = dict(cfg.get("model_overrides", {}))
    for item in args.model:
        role, model = parse_override(item)
        overrides[role] = model
    models = resolve_models(profile, overrides)
    plan = plan_install(adapter, target, profile, models)
    if not args.dry_run:
        apply_plan(plan, adapter)
    _print_plan(plan, args.dry_run)
    sys.stdout.flush()
    if plan.by_kind(CONFLICT):
        print(
            "Some files were skipped because they already exist and are not managed by "
            "AgentNexus. Rename or remove them yourself, then re-run install.",
            file=sys.stderr,
        )
        return EXIT_CONFLICT
    return EXIT_OK


def cmd_uninstall(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    plan = plan_uninstall(adapter, target)
    if not plan.actions and load_manifest(target) is None:
        print(f"AgentNexus is not installed in {target} (no manifest). Nothing to do.")
        return EXIT_OK
    if not args.dry_run:
        apply_plan(plan, adapter)
    _print_plan(plan, args.dry_run)
    preserved = plan.by_kind(PRESERVE)
    if preserved:
        print(f"{len(preserved)} user-modified file(s) were kept and are no longer tracked.")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    adapter, targets = _targets(args)
    checks = run_checks(adapter, targets, args.project_dir, detect=not args.no_detect)
    failed = any(c.status == FAIL for c in checks)
    if args.json:
        print(json.dumps({"ok": not failed, "checks": [c.to_dict() for c in checks]}, indent=2))
    else:
        for c in checks:
            print(f"[{c.status.upper():4}] {c.name}: {c.detail}")
    return EXIT_ERROR if failed else EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    adapter, targets = _targets(args)
    infos = [inspect_target(adapter, target, scope) for scope, target in targets]
    # Etkin kurulum: Claude Code'da proje kapsamı kullanıcı kapsamına baskındır.
    installed = [i for i in infos if i["installed"]]
    by_scope = {i["scope"]: i for i in installed}
    effective = by_scope.get("project") or by_scope.get("explicit") or by_scope.get("user") or infos[0]
    mem = memory_health(args.project_dir)
    data = {
        "version": __version__,
        "provider": adapter.name,
        # Geriye uyumlu üst düzey alanlar etkin kurulumu yansıtır.
        "target_dir": effective["target_dir"],
        "installed": effective["installed"],
        "installed_version": effective["version"],
        "profile": effective["profile"],
        "models": effective["models"],
        "file_count": effective["file_count"],
        "effective_scope": effective["scope"] if effective["installed"] else None,
        "installations": infos,
        "project_memory": mem,
    }
    if args.json:
        print(json.dumps(data, indent=2))
        return EXIT_OK
    print(f"AgentNexus {__version__} - provider: {adapter.display_name}")
    for info in infos:
        label = f"[{info['scope']}] {info['target_dir']}"
        if info["error"]:
            print(f"{label}: ERROR {info['error']}")
            continue
        if not info["installed"]:
            print(f"{label}: not installed")
            continue
        mark = "  (effective)" if info is effective and len(installed) > 1 else ""
        print(f"{label}: v{info['version']}, profile={info['profile']}, "
              f"{len(info['agents'])} agents, {len(info['skills'])} skills{mark}")
        for role, model in sorted(info["models"].items()):
            print(f"  nexus-{role:<14} {model}")
        print(f"  skills: {', '.join(info['skills']) or '-'}")
        if info["missing"]:
            print(f"  missing: {', '.join(info['missing'])}")
        if info["modified"]:
            print(f"  user-modified (preserved): {', '.join(info['modified'])}")
    if mem["initialized"]:
        print(f"Project memory: {mem['path']}")
        missing = [n for n, ok in mem["files"].items() if not ok]
        if missing:
            print(f"  missing files: {', '.join(missing)}")
        if mem["tasks_error"]:
            print(f"  task store ERROR: {mem['tasks_error']}")
        elif mem["tasks_file"]:
            counts = ", ".join(f"{k}={v}" for k, v in mem["task_counts"].items() if v) or "none"
            print(f"  tasks: {counts}")
        else:
            print(f"  tasks.md: {mem['open_tasks']} open, {mem['done_tasks']} done (no task state yet)")
        if mem["interrupted"]:
            print(f"  interrupted: {', '.join(mem['interrupted'])} (run 'agentnexus task recover')")
        st, ws = mem.get("state") or {}, mem.get("workspace") or {}
        if st.get("state_dir"):
            print(f"  task state: {st['state_dir']} ({st['location']} location)")
        if ws.get("mode") == "worktree":
            print("  workspaces: one git worktree per task"
                  + (f"; {ws['pending']} integrated commit(s) waiting ('agentnexus integrate --apply')"
                     if ws.get("pending") else ""))
        elif ws.get("mode"):
            print(f"  workspaces: shared project directory ({ws.get('reason')})")
    else:
        print("Project memory: not initialized (run 'agentnexus init')")
    return EXIT_OK


def _claude_home(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.expanduser()
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def cmd_metrics(args: argparse.Namespace) -> int:
    from agentnexus.tasks import TaskStore

    cmd = args.metrics_command
    if cmd == "invocation":
        ok = metrics.record(args.project_dir, "agent_invocation_reported", source="reported",
                            agent=args.agent, task=args.task, duration_s=args.duration_s,
                            session=args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
        if not ok:
            print("agentnexus: project memory not initialized; nothing recorded", file=sys.stderr)
            return EXIT_ERROR
        print(f"Recorded invocation of {args.agent} (reported; model and tokens unavailable)")
        return EXIT_OK
    if cmd == "import-session":
        home = _claude_home(args.claude_dir)
        session_dir = args.session_dir or metrics.find_session_dir(args.session_id, home / "projects")
        configured = metrics.configured_models(args.project_dir, home)
        entries = metrics.import_session(args.project_dir, session_dir, include_all=args.all_agents,
                                         include_unfinished=args.include_unfinished,
                                         configured=configured, dry_run=args.dry_run)
        if args.json:
            print(json.dumps({"imported": entries, "dry_run": args.dry_run}, indent=2))
            return EXIT_OK
        verb = "Would import" if args.dry_run else "Imported"
        print(f"{verb} {len(entries)} subagent invocation(s) from {session_dir}")
        for e in entries:
            tokens = e["tokens"]
            tok = (f"in={tokens['input_tokens']} out={tokens['output_tokens']} "
                   f"cache_read={tokens['cache_read_input_tokens']}") if tokens else "tokens unavailable"
            print(f"  {e['agent'] or 'unknown'}: models={','.join(e['runtime_models']) or 'unavailable'} "
                  f"configured={e['configured_model'] or '-'} {tok} duration={e['duration_s']}s")
        return EXIT_OK
    # summary
    events, bad = metrics.load_events(args.project_dir)
    configured = metrics.configured_models(args.project_dir, _claude_home(None))
    summary = metrics.summarize(events, configured)
    try:
        board = TaskStore(args.project_dir).load()
        summary["tasks"] = metrics.task_durations(board)
    except (ValueError, OSError) as exc:
        summary["tasks"] = []
        summary["tasks_error"] = str(exc)
    summary["unreadable_lines"] = bad
    if args.json:
        print(json.dumps(summary, indent=2))
        return EXIT_OK
    print("Agents:")
    if not summary["agents"]:
        print("  no invocations recorded")
    def usage_text(tokens, calls, duration) -> str:
        if not tokens:
            return "tokens unavailable"
        return (f"model calls={calls if calls is not None else 'unknown'} | tokens: input={tokens['input_tokens']} "
                f"output={tokens['output_tokens']} cache-read={tokens['cache_read_input_tokens']} "
                f"cache-write={tokens['cache_creation_input_tokens']} | agent time={duration:.0f}s")

    for name, a in sorted(summary["agents"].items()):
        print(f"  {name}: {a['invocations']} invocation(s) ({a['from_transcript']} from transcript, "
              f"{a['reported_only']} reported), configured={a['configured_model'] or '-'}, "
              f"runtime={','.join(a['runtime_models']) or 'unverified'}")
        print(f"      {usage_text(a['tokens'], a['model_calls'], a['duration_s'])}")
    if summary["agents"]:
        totals = summary["totals"]
        print(f"  TOTAL: {totals['invocations']} invocation(s)")
        print(f"      {usage_text(totals['tokens'], totals['model_calls'], totals['agent_duration_s'])}")
    print("Cost: unknown (Claude Code does not report it to AgentNexus) | Remaining quota: unknown (not exposed "
          "by Claude Code)")
    v = summary["verifications"]
    print(f"Verifications: {v['runs']} run(s), {v['passed']} passed, {v['failed']} failed")
    print("Tasks:")
    for t in summary["tasks"]:
        dur = f"{t['duration_s']:.0f}s" if t["duration_s"] is not None else "-"
        print(f"  {t['task']} {t['state']:<9} duration={dur} attempts={t['attempts']}")
    if not summary["tasks"]:
        print("  none")
    return EXIT_OK


_COMMANDS = {
    "extensions": cmd_extensions,
    "init": cmd_init,
    "install": cmd_install,
    "uninstall": cmd_uninstall,
    "doctor": cmd_doctor,
    "status": cmd_status,
    "task": cmd_task,
    "state": cmd_state,
    "learn": cmd_learn,
    "brief": cmd_brief,
    "integrate": cmd_integrate,
    "workspace": cmd_workspace,
    "metrics": cmd_metrics,
    "detect": cmd_detect,
    "models": cmd_models,
    "orchestrator": cmd_orchestrator,
    "hook": cmd_hook,
    "agents-json": cmd_agents_json,
    "config": cmd_config,
    "memory": cmd_memory,
    "approval": cmd_approval,
    "sandbox-settings": cmd_sandbox_settings,
}


def main(argv: Sequence[str] | None = None) -> int:
    # Yerel kod sayfası UTF-8 değilse (ör. Windows cp1252/cp1254) ASCII dışı görev
    # başlıkları ya da yollar yazdırılırken çökmek yerine kaçış dizisi kullanılır.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # `task verify ID [seçenekler] -- <komut>`: ayraçtan sonrası olduğu gibi komuttur.
    trailing: list[str] | None = None
    if "--" in argv:
        cut = argv.index("--")
        argv, trailing = argv[:cut], argv[cut + 1:]
    args = parser.parse_args(argv)
    if trailing is not None:
        if getattr(args, "task_command", None) != "verify" and getattr(args, "config_command", None) != "test-command":
            parser.error("'--' is only valid for 'agentnexus task verify' and 'agentnexus config test-command'")
        args.cmd = trailing
    # Proje kökü: --project-dir verilmediyse en yakın AgentNexus projesi (alt dizinden de çalışsın).
    if args.command in ("metrics", "orchestrator", "models") and not any(
            a == "--project-dir" or a.startswith("--project-dir=") for a in argv):
        from agentnexus.cli_tasks import resolve_project_dir
        args.project_dir = resolve_project_dir(None)
    try:
        return _COMMANDS[args.command](args)
    except (
        UnsupportedProviderError,
        ProfileError,
        ConfigError,
        ManifestError,
        InstallError,
        ValueError,
        OSError,
    ) as exc:
        print(f"agentnexus: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
