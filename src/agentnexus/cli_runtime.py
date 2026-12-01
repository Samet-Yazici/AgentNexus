"""`detect`, `models`, `orchestrator` ve `hook` komutları (Claude Code'a özgü çalışma zamanı)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from agentnexus import metrics
from agentnexus.detect import detect, find_project_root
from agentnexus.fsutil import atomic_write_text, file_lock, safe_join
from agentnexus.installer import PRESERVE, CONFLICT, apply_plan, plan_install
from agentnexus.manifest import load_manifest
from agentnexus.models import QUOTA_UNKNOWN, ProbeError, live_probe, static_check
from agentnexus.guards import Denied, check_bash, check_write
from agentnexus.memory import ConfigError, load_config
from agentnexus.profiles import (
    CUSTOM_BASE,
    DEFAULT_PROFILE,
    FALLBACK_CHAIN,
    ORCHESTRATOR,
    ORCHESTRATOR_MODELS,
    PROFILE_NAMES,
    is_valid_model,
    model_family,
    parse_override,
    resolve_models,
)
from agentnexus.providers import get_provider
from agentnexus.providers.claude_code import orchestrator_mode
from agentnexus.tasks import TaskError, TaskStore
from agentnexus.hooks import (  # noqa: F401 - eski içe aktarma yolları çalışmaya devam etsin
    GUARD_STATE_NAME,
    claude_home,
    cmd_hook,
    guard_state_path,
    guards_observed,
    mark_guard,
)

EXIT_OK, EXIT_ERROR, EXIT_UNAVAILABLE, EXIT_BUSY = 0, 1, 7, 8
MEMORY_LOCK_RELPATH = ".agentnexus/memory.lock"


def add_runtime_parsers(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("extensions", help="read-only catalogue of configured Claude Code skills and plugins")
    ext = p.add_subparsers(dest="extensions_command", required=True)
    p = ext.add_parser("list", help="list small metadata summaries; never install or invoke anything")
    p.add_argument("--project-dir", type=Path, default=None)
    p.add_argument("--query", default="")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("detect", help="classify the current directory (empty/new/existing/initialized); read-only")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--json", action="store_true")

    p_models = sub.add_parser("models", help="verify configured models (static; --live probes the account)")
    msub = p_models.add_subparsers(dest="models_command", required=True)
    p = msub.add_parser("check", help="check model values; --live runs one tiny request per model (uses quota)")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--claude-dir", type=Path, default=None)
    p.add_argument("--live", action="store_true", help="probe each model with a one-turn request (costs usage)")
    p.add_argument("--model", action="append", default=[], help="probe this model instead (repeatable)")
    p.add_argument("--json", action="store_true")

    p_orch = sub.add_parser("orchestrator", help="orchestrator model, fallback and quota status")
    osub = p_orch.add_subparsers(dest="orchestrator_command", required=True)
    p = osub.add_parser("status", help="configured orchestrator model and mode per scope")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--claude-dir", type=Path, default=None)
    p.add_argument("--json", action="store_true")
    p = osub.add_parser("use", help="switch the orchestrator model at a safe task boundary (fallback/restore)")
    p.add_argument("model", help="fable (restore), opus (preferred fallback), sonnet (restricted) or a full id")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--scope", choices=("user", "project"), default=None,
                   help="installation to change (default: the effective one)")
    p.add_argument("--claude-dir", type=Path, default=None)
    p.add_argument("--live-check", action="store_true", help="probe the model first and refuse if unavailable")
    p.add_argument("--force", action="store_true", help="switch even while tasks are active")
    p.add_argument("--reason", default="")

    for name, text in (("fallback", "switch to the next model in the chain fable -> opus -> sonnet"),
                       ("restore", "return the orchestrator to the profile default (normally fable)")):
        p = osub.add_parser(name, help=text + " at a safe task boundary")
        p.add_argument("--project-dir", type=Path, default=Path.cwd())
        p.add_argument("--scope", choices=("user", "project"), default=None)
        p.add_argument("--claude-dir", type=Path, default=None)
        p.add_argument("--live-check", action="store_true", help="probe the target model first")
        p.add_argument("--force", action="store_true", help="switch even while tasks are active")
        p.add_argument("--reason", default="")

    p = sub.add_parser("agents-json", help="print the agent definitions as JSON for 'claude --agents' "
                                           "(guard hooks stay active in -p runs)")
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--profile", choices=PROFILE_NAMES, default=None)
    p.add_argument("--model", action="append", default=[], metavar="ROLE=MODEL")

    p_hook = sub.add_parser("hook", help="handlers for Claude Code hooks (read hook JSON on stdin)")
    hsub = p_hook.add_subparsers(dest="hook_command", required=True)
    hsub.add_parser("post-agent", help="PostToolUse(Agent)/Stop: import finished nexus-* subagents; always exits 0")
    hsub.add_parser("subagent-stop", help="SubagentStop handler for user-configured hooks; always exits 0")
    p = hsub.add_parser("guard-bash", help="PreToolUse(Bash) guard; exits 2 to block the command")
    p.add_argument("role", choices=("orchestrator", "writer", "session"))
    p = hsub.add_parser("guard-write", help="PreToolUse(Write|Edit) guard; exits 2 to block the write")
    p.add_argument("role", nargs="?", choices=("writer", "session"), default="writer")
    hsub.add_parser("guard-skill", help="PreToolUse(Skill): check current extension metadata and task identity")
    hsub.add_parser("guard-read", help="PreToolUse(Read|Grep|Glob): point a writer agent's reads at its task "
                                       "workspace; never blocks")
    p = hsub.add_parser("stop-failure", help="StopFailure handler: record an API failure category; always exits 0")
    p.add_argument("category")


# --- detect -----------------------------------------------------------------

def cmd_extensions(args: argparse.Namespace) -> int:
    from agentnexus.cli_tasks import resolve_project_dir
    from agentnexus.extensions import inventory
    try:
        data = inventory(resolve_project_dir(args.project_dir), claude_home(), query=args.query, limit=args.limit)
    except ValueError as exc:
        print(f"agentnexus: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(json.dumps(data, ensure_ascii=True, indent=2))
    else:
        for item in data["items"]:
            flags = "user-only" if not item["model_invocable"] else item["context"]
            print(f"{item['id']}  [{item['source']}/{item['kind']}; {flags}]  {item['description']}")
        if not data["items"]:
            print("No matching configured extensions found.")
        if data["truncated"]:
            print("Catalogue truncated; narrow --query.")
        for warning in data["warnings"]:
            print(f"warning: {warning}")
        print("Metadata only; Claude Code verifies availability and permissions at invocation.")
    return EXIT_OK

def cmd_detect(args: argparse.Namespace) -> int:
    info = detect(args.project_dir)
    if args.json:
        print(json.dumps(info, indent=2))
        return EXIT_OK
    print(f"Project root: {info['project_root']}")
    print(f"Kind: {info['kind']}" + (f"  (refused: {info['refuse_reason']})" if info["refuse_reason"] else ""))
    if info["markers"]:
        print(f"Markers: {', '.join(info['markers'])}")
    cfg = info["user_claude_config"]
    kept = [k for k in ("CLAUDE.md", "settings") if cfg[k]] + cfg["agents"] + cfg["skills"]
    if kept:
        print(f"User Claude configuration (preserved): {', '.join(kept)}")
    return EXIT_OK


# --- kurulum hedefleri --------------------------------------------------------

def _installations(project_dir: Path, claude_dir: Path | None) -> list[tuple[str, Path]]:
    if claude_dir is not None:
        return [("explicit", claude_dir.expanduser())]
    user = claude_home()
    project = Path(project_dir) / ".claude"
    if user.resolve() == project.resolve():
        return [("user", user)]
    return [("project", project), ("user", user)]  # Claude Code önceliği: proje önce


def _orchestrator_info(scope: str, target: Path) -> dict:
    manifest = load_manifest(target)
    if manifest is None:
        return {"scope": scope, "target_dir": str(target), "installed": False}
    model = manifest.models.get(ORCHESTRATOR)
    base = manifest.profile if manifest.profile in ORCHESTRATOR_MODELS else CUSTOM_BASE
    default = ORCHESTRATOR_MODELS[base]
    return {
        "scope": scope,
        "target_dir": str(target),
        "installed": True,
        "profile": manifest.profile,
        "orchestrator_model": model,
        "mode": orchestrator_mode(model) if model else None,
        "profile_default": default,
        "fallback_active": model is not None and model_family(model) != model_family(default),
    }


def _active_tasks(project_dir: Path) -> list[str]:
    try:
        return [t.id for t in TaskStore(project_dir).load().active()]
    except (TaskError, OSError, ValueError):
        return []


def _last_probes(project_dir: Path) -> dict:
    try:
        events, _ = metrics.load_events(project_dir)
    except (OSError, ValueError):
        return {}
    out: dict = {}
    for e in events:
        if e.get("event") == "model_probe":
            out[e.get("requested")] = {k: e.get(k) for k in ("at", "available", "runtime_models", "error")}
    return out


def _recent_failures(project_dir: Path, limit: int = 5) -> list[dict]:
    """Hook'ların kaydettiği API hataları (kota, erişilemezlik...). Kalan kota değildir."""
    try:
        events, _ = metrics.load_events(project_dir)
    except (OSError, ValueError):
        return []
    rows = [{k: e.get(k) for k in ("at", "event", "category", "agent", "source")}
            for e in events if e.get("event") in ("api_failure", "agent_failure")]
    return rows[-limit:]


def _fallback_approvals(project_dir: Path) -> list[dict]:
    """Fable dışı bir modelin (doğrulanmış) verdiği kritik onaylar: Fable dönünce gözden geçirilebilir."""
    try:
        board = TaskStore(project_dir).load()
    except (TaskError, OSError, ValueError):
        return []
    out = []
    for task in board.tasks.values():
        for e in task.evidence:
            if e.get("kind") == "review" and e.get("reviewer") == ORCHESTRATOR and e.get("verdict") == "approve":
                runtime = e.get("verified_runtime_model")
                if runtime and model_family(runtime) != "fable":
                    out.append({"task": task.id, "evidence": e["id"], "runtime_model": runtime, "at": e["at"]})
    return out


def cmd_orchestrator(args: argparse.Namespace) -> int:
    if args.orchestrator_command == "status":
        infos = [_orchestrator_info(scope, target) for scope, target in _installations(args.project_dir,
                                                                                       args.claude_dir)]
        effective = next((i for i in infos if i["installed"]), None)
        data = {
            "installations": infos,
            "effective": effective,
            "active_tasks": _active_tasks(args.project_dir),
            "quota": QUOTA_UNKNOWN,
            "last_probes": _last_probes(args.project_dir),
            "recent_failures": _recent_failures(args.project_dir),
            "approvals_by_fallback_model": _fallback_approvals(args.project_dir),
            "native_fallback": "Claude Code's --fallback-model / fallbackModel covers an unavailable or "
                               "overloaded model, not usage limits. AgentNexus does not set it.",
        }
        if args.json:
            print(json.dumps(data, indent=2))
            return EXIT_OK
        for i in infos:
            if not i["installed"]:
                print(f"[{i['scope']}] not installed")
                continue
            flag = "  FALLBACK ACTIVE" if i["fallback_active"] else ""
            print(f"[{i['scope']}] orchestrator={i['orchestrator_model']} mode={i['mode']} "
                  f"(profile {i['profile']} default: {i['profile_default']}){flag}")
        print(f"Active tasks: {', '.join(data['active_tasks']) or 'none'}")
        print(f"Remaining quota: unknown — {QUOTA_UNKNOWN['reason']}")
        for model, p in data["last_probes"].items():
            state = "available" if p["available"] else f"UNAVAILABLE ({p['error']})"
            print(f"Last probe {model}: {state} at {p['at']}")
        for f in data["recent_failures"]:
            print(f"Recorded failure: {f['category']} ({f['event']}, agent {f['agent'] or '-'}) at {f['at']}")
        if any(f["category"] == "rate_limit" for f in data["recent_failures"]):
            print("A usage limit was hit. There is no automatic switch for limits: at a safe task boundary run "
                  "'agentnexus orchestrator fallback', and 'agentnexus orchestrator restore' when the limit resets.")
        for a in data["approvals_by_fallback_model"]:
            print(f"Approved in fallback mode: {a['task']} {a['evidence']} by {a['runtime_model']} "
                  "(re-examine when Fable is restored)")
        return EXIT_OK

    if args.orchestrator_command in ("fallback", "restore"):
        found = [t for _s, t in _installations(args.project_dir, args.claude_dir) if load_manifest(t) is not None]
        if args.scope:
            found = [claude_home() if args.scope == "user" else Path(args.project_dir) / ".claude"]
        manifest = load_manifest(found[0]) if found else None
        if manifest is None:
            print("agentnexus: error: AgentNexus is not installed (run 'agentnexus install')", file=sys.stderr)
            return EXIT_ERROR
        current = manifest.models.get(ORCHESTRATOR, "")
        base = manifest.profile if manifest.profile in ORCHESTRATOR_MODELS else CUSTOM_BASE
        if args.orchestrator_command == "restore":
            args.model = ORCHESTRATOR_MODELS[base]
        else:
            family = model_family(current)
            position = FALLBACK_CHAIN.index(family) if family in FALLBACK_CHAIN else len(FALLBACK_CHAIN) - 1
            if position >= len(FALLBACK_CHAIN) - 1:
                print(f"agentnexus: the orchestrator is already on the last fallback ({current}). There is no "
                      "further model to fall back to; wait for a limit to reset or approve critical tasks "
                      "yourself with 'agentnexus task approve'.", file=sys.stderr)
                return EXIT_ERROR
            args.model = FALLBACK_CHAIN[position + 1]
        if model_family(args.model) == model_family(current):
            print(f"Orchestrator already uses {current}; nothing to change.")
            return EXIT_OK

    # use / fallback / restore
    model = args.model
    if not is_valid_model(model) or model == "inherit":
        print(f"agentnexus: error: invalid orchestrator model {model!r}", file=sys.stderr)
        return EXIT_ERROR
    if args.claude_dir is not None:
        scope, target = "explicit", args.claude_dir.expanduser()
    elif args.scope:
        scope = args.scope
        target = claude_home() if scope == "user" else Path(args.project_dir) / ".claude"
    else:
        found = [(s, t) for s, t in _installations(args.project_dir, None) if load_manifest(t) is not None]
        if not found:
            print("agentnexus: error: AgentNexus is not installed (run 'agentnexus install')", file=sys.stderr)
            return EXIT_ERROR
        scope, target = found[0]
    manifest = load_manifest(target)
    if manifest is None:
        print(f"agentnexus: error: AgentNexus is not installed in {target}", file=sys.stderr)
        return EXIT_ERROR
    active = _active_tasks(args.project_dir)
    if active and not args.force:
        print(f"agentnexus: not switching: task(s) {', '.join(active)} are active. Switch at a safe task "
              "boundary (after they complete or are recovered), or use --force.", file=sys.stderr)
        return EXIT_BUSY
    if args.live_check:
        try:
            probe = live_probe(model)
        except ProbeError as exc:
            print(f"agentnexus: probe failed: {exc}", file=sys.stderr)
            return EXIT_UNAVAILABLE
        metrics.record(args.project_dir, "model_probe", **probe)
        if not probe["available"]:
            print(f"agentnexus: {model} is not available: {probe['error']}", file=sys.stderr)
            return EXIT_UNAVAILABLE
    adapter = get_provider(manifest.provider)
    models = dict(manifest.models)
    previous = models.get(ORCHESTRATOR)
    models[ORCHESTRATOR] = model
    plan = plan_install(adapter, target, manifest.profile, models)
    orch_path = f"agents/nexus-{ORCHESTRATOR}.md"
    blocked = [a for a in plan.actions if a.relpath == orch_path and a.kind in (PRESERVE, CONFLICT)]
    if blocked:
        print(f"agentnexus: error: {orch_path} was modified by you ({blocked[0].reason}); AgentNexus will not "
              "overwrite it. Edit its 'model:' line yourself or restore the file.", file=sys.stderr)
        return EXIT_ERROR
    apply_plan(plan, adapter)
    metrics.record(args.project_dir, "orchestrator_switch", scope=scope, previous=previous, model=model,
                   reason=args.reason or None)
    print(f"[{scope}] orchestrator: {previous} -> {model} (mode: {orchestrator_mode(model)}). "
          "Takes effect the next time nexus-orchestrator is invoked.")
    if model_family(model) == "sonnet":
        print("Restricted mode: the orchestrator will not approve critical tasks; they wait for Fable/Opus "
              "or for your approval in a terminal (agentnexus task approve ID).")
    return EXIT_OK


def cmd_agents_json(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.project_dir) or {}
    except ConfigError:
        cfg = {}
    profile = args.profile or cfg.get("profile") or DEFAULT_PROFILE
    overrides = dict(cfg.get("model_overrides", {}))
    for item in args.model:
        role, model = parse_override(item)
        overrides[role] = model
    adapter = get_provider("claude-code")
    print(json.dumps(adapter.agents_json(resolve_models(profile, overrides))))
    return EXIT_OK


# --- models -------------------------------------------------------------------

def cmd_models(args: argparse.Namespace) -> int:
    configured = metrics.configured_models(args.project_dir, claude_home(args.claude_dir))
    report: dict = {"configured": static_check(configured), "live": [], "quota": QUOTA_UNKNOWN}
    bad = [r for r in report["configured"] if not r["valid_format"]]
    if args.live:
        targets = args.model or sorted({m for m in configured.values() if m != "inherit"})
        for model in targets:
            try:
                probe = live_probe(model)
            except ProbeError as exc:
                probe = {"requested": model, "available": False, "runtime_models": [], "error": str(exc)}
            report["live"].append(probe)
            metrics.record(args.project_dir, "model_probe", **probe)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if not configured:
            print("No AgentNexus installation found (project or user scope).")
        for r in report["configured"]:
            mark = "ok " if r["valid_format"] else "BAD"
            print(f"  [{mark}] {r['role']:<14} {r['model']}")
        for p in report["live"]:
            if p["available"]:
                print(f"  live {p['requested']}: available, runtime model(s): {', '.join(p['runtime_models'])}")
            else:
                print(f"  live {p['requested']}: UNAVAILABLE — {p['error']}")
        if not args.live:
            print("Static check only. Add --live to verify availability with a real one-turn request "
                  "(uses your Claude usage).")
        print(f"Remaining quota: unknown — {QUOTA_UNKNOWN['reason']}")
    unavailable = [p for p in report["live"] if not p["available"]]
    return EXIT_ERROR if bad else (EXIT_UNAVAILABLE if unavailable else EXIT_OK)


# --- config / memory / review packet -------------------------------------------

MEMORY_NOTES = {"progress": "progress.md", "decisions": "decisions.md", "test-results": "test-results.md"}
# `config set` ile değiştirilebilen ayarlar (kullanıcının kararı; ajanlar bu komutu çalıştıramaz).
SETTABLE = ("integration.apply", "workspace.mode", "workspace.cleanup", "learning.enabled",
            "learning.auto_activate", "learning.auto_activate_agent_text", "learning.packet_budget_tokens",
            "learning.max_rules_per_packet")
_BOOL_SETTINGS = ("learning.enabled", "learning.auto_activate", "learning.auto_activate_agent_text")
_INT_SETTINGS = ("learning.packet_budget_tokens", "learning.max_rules_per_packet")
PACKET_DIR_RELPATH = ".agentnexus/reviews"
MAX_DIFF_CHARS = 200_000


def add_project_parsers(sub: argparse._SubParsersAction) -> None:
    p_cfg = sub.add_parser("config", help="project settings (.agentnexus/config.json)")
    csub = p_cfg.add_subparsers(dest="config_command", required=True)
    p = csub.add_parser("show", help="print the effective settings")
    p.add_argument("--project-dir", type=Path, default=None)
    p.add_argument("--json", action="store_true")
    p = csub.add_parser("test-command", help="pin (or clear) the only command 'task verify' may run: "
                                             "config test-command -- pytest -q")
    p.add_argument("--project-dir", type=Path, default=None)
    p.add_argument("--clear", action="store_true")
    p.set_defaults(cmd=[])
    p = csub.add_parser("set", help="change one setting: " + ", ".join(sorted(SETTABLE)))
    p.add_argument("key", choices=sorted(SETTABLE))
    p.add_argument("value")
    p.add_argument("--project-dir", type=Path, default=None)

    p_mem = sub.add_parser("memory", help="append a dated note to project memory (atomic, locked)")
    msub = p_mem.add_subparsers(dest="memory_command", required=True)
    p = msub.add_parser("append", help="append to progress, decisions or test-results")
    p.add_argument("note", choices=sorted(MEMORY_NOTES))
    p.add_argument("--text", required=True)
    p.add_argument("--project-dir", type=Path, default=None)


def cmd_config(args: argparse.Namespace) -> int:
    from agentnexus.cli_tasks import resolve_project_dir
    from agentnexus.memory import CONFIG_FILENAME, memory_root
    from agentnexus.settings import load_settings, validate_settings

    project = resolve_project_dir(args.project_dir)
    path = memory_root(project) / CONFIG_FILENAME
    if args.config_command == "show":
        settings = load_settings(project)
        if args.json:
            print(json.dumps(settings, indent=2))
        else:
            for section, values in settings.items():
                for key, value in values.items():
                    print(f"{section}.{key} = {json.dumps(value)}")
            if not settings["quality_gates"]["test_command"]:
                print("note: no test command is pinned; the tests gate accepts any executed command. Pin one "
                      "with: agentnexus config test-command -- <command>")
        return EXIT_OK
    if not path.is_file():
        print(f"agentnexus: error: {path} not found (run 'agentnexus init')", file=sys.stderr)
        return EXIT_ERROR
    if args.config_command == "set":
        section, key = args.key.split(".", 1)
        value = args.value
        if section == "learning":
            # Neyin onaysız etkinleşeceği kullanıcının kararıdır: ajanlar ve oturum bu ayarları değiştiremez.
            from agentnexus.cli_tasks import _is_interactive
            if not _is_interactive():
                print(f"agentnexus: '{args.key}' decides what this project learns without asking you; change it "
                      "yourself in a terminal application outside Claude (not from inside a Claude Code session, "
                      f"a script or a pipe):\n  agentnexus config set {args.key} {args.value} --project-dir "
                      f"{project}", file=sys.stderr)
                return EXIT_ERROR
        if args.key in _BOOL_SETTINGS:
            if value.lower() not in ("true", "false", "on", "off"):
                print(f"agentnexus: error: {args.key} must be true or false", file=sys.stderr)
                return EXIT_ERROR
            value = value.lower() in ("true", "on")
        elif args.key in _INT_SETTINGS:
            if not value.isdigit():
                print(f"agentnexus: error: {args.key} must be a whole number", file=sys.stderr)
                return EXIT_ERROR
            value = int(value)
        with file_lock(safe_join(project, MEMORY_LOCK_RELPATH)):
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw[section] = {**(raw.get(section) or {}), key: value}
            validate_settings(raw)  # geçersiz değer yazılmadan reddedilir
            atomic_write_text(safe_join(project, f".agentnexus/{CONFIG_FILENAME}"), json.dumps(raw, indent=2) + "\n")
        metrics.record(project, "config_changed", key=args.key, value=value,
                       session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
        print(f"{args.key} = {json.dumps(value) if not isinstance(value, str) else value}")
        return EXIT_OK
    command = list(args.cmd)
    if not args.clear and not command:
        print("agentnexus: error: give the command after '--' (or use --clear)", file=sys.stderr)
        return EXIT_ERROR
    with file_lock(safe_join(project, MEMORY_LOCK_RELPATH)):
        raw = json.loads(path.read_text(encoding="utf-8"))
        gates_cfg = dict(raw.get("quality_gates") or {})
        gates_cfg["test_command"] = None if args.clear else command
        raw["quality_gates"] = gates_cfg
        validate_settings(raw)  # geçersizse yazmadan hata ver
        atomic_write_text(safe_join(project, f".agentnexus/{CONFIG_FILENAME}"), json.dumps(raw, indent=2) + "\n")
    metrics.record(project, "config_changed", key="quality_gates.test_command",
                   value=None if args.clear else command,
                   session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
    print("test command cleared" if args.clear else f"test command pinned: {' '.join(command)}")
    return EXIT_OK


def cmd_memory(args: argparse.Namespace) -> int:
    """Bellek notuna tarihli bir giriş ekler: kilitli ve atomik (paralel ajanlar birbirini ezmez)."""
    from datetime import datetime, timezone

    from agentnexus.cli_tasks import resolve_project_dir

    project = resolve_project_dir(args.project_dir)
    text = args.text.strip()
    if not text:
        print("agentnexus: error: --text must not be empty", file=sys.stderr)
        return EXIT_ERROR
    relpath = f".agentnexus/memory/{MEMORY_NOTES[args.note]}"
    target = safe_join(project, relpath)
    if not target.parent.is_dir():
        print(f"agentnexus: error: {target.parent} not found (run 'agentnexus init')", file=sys.stderr)
        return EXIT_ERROR
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with file_lock(safe_join(project, MEMORY_LOCK_RELPATH)):
        existing = target.read_text(encoding="utf-8") if target.is_file() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        atomic_write_text(target, f"{existing}\n## {stamp}\n\n{text[:20000]}\n")
    print(f"appended to {relpath}")
    return EXIT_OK


def write_review_packet(project: Path, task) -> Path:
    """Salt-okunur inceleyiciler için inceleme paketi: değişen dosyalar, diff, test kanıtı.

    İnceleyicilerin Bash'i yoktur; paket olmadan diff'in orkestratörün (Fable)
    bağlamından geçmesi gerekirdi. Paket `.agentnexus/reviews/<ID>.md` dosyasına
    yazılır; inceleyici onu Read ile okur. Görevin çalışma alanı varsa fark,
    görev dalının bütünleştirme dalına göre farkıdır (commit'e bağlı).
    """
    import subprocess

    from agentnexus import gates, workspace
    from agentnexus.cli_flow import changed, fingerprint, work_dir, ws_of
    from agentnexus.settings import load_settings

    settings = load_settings(project)
    scopes = task.write_scopes()
    paths = [s or "." for s in scopes] or ["."]
    ws = ws_of(task)
    base_dir = work_dir(project, task)
    content_fingerprint = fingerprint(project, task)
    lines = [f"# Review packet {task.id}", "",
             f"- Title: {task.title}", f"- Agent: {task.agent or '-'}  Priority: {task.priority}  "
             f"Kind: {task.kind}  Round: {task.epoch}  State: {task.state}",
             f"- Declared files: {', '.join(task.files) or '(none declared)'}",
             f"- Content reviewed: {content_fingerprint or 'not available'}"
             + (" (git tree of the task commit)" if ws else " (hash of the declared files)"),
             f"- Read the changed files under: `{base_dir}`", ""]
    from agentnexus.approvals import REVIEW_MARKER
    from agentnexus.state import project_id
    lines += ["## Authenticated review response", "",
              "Return your own final response with `VERDICT: approve` or `VERDICT: changes-requested` "
              "as its first line. After your findings, include exactly one matching line below, "
              "without a code fence. Do not approve unavailable content. The orchestrator relays your "
              "verdict; AgentNexus checks your read-only agent transcript, project, round and fingerprint.", ""]
    for verdict in ("approve", "changes-requested"):
        payload = {"project_id": project_id(project), "task_id": task.id, "epoch": task.epoch,
                   "fingerprint": content_fingerprint, "verdict": verdict}
        lines.append(REVIEW_MARKER + json.dumps(payload, ensure_ascii=True, sort_keys=True))
    lines.append("")
    if task.description:
        lines += ["## Acceptance criteria", "", task.description, ""]
    lines += ["## Test evidence (current round)", ""]
    runs = [e for e in task.evidence if e.get("kind") in ("test", "baseline") and e.get("epoch", 0) == task.epoch]
    for e in runs:
        lines.append(f"- {e['id']} ({e['kind']}): `{' '.join(e.get('command', []))}` exit {e.get('exit_code')} "
                     f"({e.get('duration_s')}s)" + (f"; failing: {', '.join(e['failing'][:20])}"
                                                    if e.get("failing") else ""))
    if not runs:
        lines.append("- none recorded")
    if runs and runs[-1].get("tail"):
        lines += ["", "```", runs[-1]["tail"], "```"]
    lines += ["", "## Open findings", ""]
    lines += [f"- {f['id']} [{f['severity']}] {f['summary']}" for f in task.findings if f.get("status") == "open"] \
        or ["- none"]
    if ws:
        entries = changed(project, task) or []
        touched = gates.changed_tests(entries, settings)
        lines += ["", "## Changed files (task branch against the integrated state)", ""]
        lines += [f"- {e['status']} `{e['path']}`" for e in entries] or ["- (no changes)"]
        if touched:
            lines += ["", "## Existing test files changed or deleted — judge each one", ""]
            lines += [f"- `{p}`: is the change justified, or does it weaken the test?" for p in touched]
        try:
            from agentnexus import state
            diff = workspace.diff_text(state.canonical_root(project), workspace.INTEGRATION_BRANCH,
                                       workspace.task_branch(task.id), MAX_DIFF_CHARS)
        except workspace.WorkspaceError as exc:
            diff = f"(diff unavailable: {exc})"
        lines += ["", "## Diff", "", "```diff", diff.rstrip() or "(empty)", "```"]
        target = safe_join(project, f"{PACKET_DIR_RELPATH}/{task.id}.md")
        atomic_write_text(target, "\n".join(lines) + "\n")
        return target

    def git(*args: str) -> str | None:
        # Harici diff sürücüsü, textconv ve fsmonitor devre dışı: git başka program çalıştırmasın.
        try:
            out = subprocess.run(["git", "--no-pager", "-c", "core.fsmonitor=false", *args, "--", *paths],
                                 cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout if out.returncode == 0 else None

    status = git("status", "--porcelain", "--untracked-files=all")
    if status is None:
        lines += ["", "## Changes", "", "Not a git repository (or git unavailable): read the declared files "
                                         "directly."]
    else:
        lines += ["", "## Changed files (git status)", "", "```", status.rstrip() or "(no changes)", "```"]
        diff = git("diff", "--no-ext-diff", "--no-textconv", "HEAD") or git("diff", "--no-ext-diff",
                                                                           "--no-textconv") or ""
        if len(diff) > MAX_DIFF_CHARS:
            diff = diff[:MAX_DIFF_CHARS] + "\n… diff truncated; read the files directly …\n"
        lines += ["", "## Diff against HEAD (tracked files)", "", "```diff", diff.rstrip() or "(empty)", "```",
                  "", "Untracked files are listed above with `??`; read them in full."]
    target = safe_join(project, f"{PACKET_DIR_RELPATH}/{task.id}.md")
    atomic_write_text(target, "\n".join(lines) + "\n")
    return target


# --- onay parolası ve sandbox önerisi --------------------------------------------

def add_user_parsers(sub: argparse._SubParsersAction) -> None:
    p_appr = sub.add_parser("approval", help="approval passphrase: a knowledge factor for 'task approve'")
    asub = p_appr.add_subparsers(dest="approval_command", required=True)
    asub.add_parser("status", help="is an approval passphrase set?")
    asub.add_parser("set-passphrase", help="set or change the passphrase (interactive terminal only)")
    asub.add_parser("clear", help="remove the passphrase (asks for it first)")

    p = sub.add_parser("sandbox-settings", help="print Claude Code sandbox settings JSON for "
                                                "'claude --settings \"$(agentnexus sandbox-settings)\"'")
    p.add_argument("--project-dir", type=Path, default=None)


def cmd_approval(args: argparse.Namespace) -> int:
    import getpass

    from agentnexus import userauth
    from agentnexus.cli_tasks import _is_interactive

    if args.approval_command == "status":
        print("approval passphrase: " + ("set" if userauth.is_configured() else "not set")
              + f" ({userauth.user_dir() / 'approval.json'})")
        return EXIT_OK
    if not _is_interactive():
        print("agentnexus: the approval passphrase can only be managed by you in your own terminal "
              "(not from inside a Claude Code session, a script or a pipe).", file=sys.stderr)
        return EXIT_ERROR
    if userauth.is_configured() and not userauth.verify(getpass.getpass("Current approval passphrase: ")):
        print("agentnexus: wrong passphrase; nothing changed.", file=sys.stderr)
        return EXIT_ERROR
    if args.approval_command == "clear":
        userauth.clear()
        print("approval passphrase removed")
        return EXIT_OK
    first = getpass.getpass("New approval passphrase: ")
    if first != getpass.getpass("Repeat: "):
        print("agentnexus: the two entries differ; nothing changed.", file=sys.stderr)
        return EXIT_ERROR
    try:
        path = userauth.set_passphrase(first)
    except ValueError as exc:
        print(f"agentnexus: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"approval passphrase set ({path}). 'agentnexus task approve' will now ask for it.")
    return EXIT_OK


def cmd_sandbox_settings(args: argparse.Namespace) -> int:
    """Claude Code'un Bash sandbox'ı için önerilen OTURUM ayarları (hiçbir dosyaya yazılmaz).

    Sandbox oturum düzeyindedir: Bash'i çalışma dizinine hapseder ama görev başına
    dosya kapsamı uygulayamaz. Görev durumu proje dışında tutulduğu için durum
    dizinine yazma izni AÇIKÇA verilir — yoksa ajanların sandbox içinden çağırdığı
    `agentnexus` komutu durumu yazamazdı. Bu, o dizini ajanların kabuğuna da açar:
    sandbox açıkken bile görev durumu kurcalamaya karşı korunmuş DEĞİLDİR.
    """
    from agentnexus import state, userauth
    from agentnexus.cli_tasks import resolve_project_dir

    root = resolve_project_dir(args.project_dir).resolve()
    # `.git/config`: bir ajan oraya `core.fsmonitor`, takma ad ya da sayfalayıcı yazarsa, kullanıcı
    # sandbox DIŞINDA bir git komutu çalıştırdığında devreye girerdi. Görev akışı bu dosyaya yazmaz
    # (test: test_workspace_flow_does_not_need_to_write_git_config).
    filesystem = {"denyWrite": [str(root / ".claude"), str(root / ".git" / "hooks"),
                                str(root / ".git" / "config"), str(userauth.user_dir() / "approval.json")]}
    if state.location(root) == "user":
        filesystem["allowWrite"] = [str(state.state_dir(root))]
    print(json.dumps({"sandbox": {"enabled": True, "filesystem": filesystem}}, indent=2))
    return EXIT_OK
