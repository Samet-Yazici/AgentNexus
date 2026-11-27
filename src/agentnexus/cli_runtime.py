"""`detect`, `models`, `orchestrator` ve `hook` komutları (Claude Code'a özgü çalışma zamanı)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from agentnexus import metrics
from agentnexus.detect import detect, find_project_root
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

EXIT_OK, EXIT_ERROR, EXIT_UNAVAILABLE, EXIT_BUSY = 0, 1, 7, 8


def claude_home(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit.expanduser()
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def add_runtime_parsers(sub: argparse._SubParsersAction) -> None:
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
    p.add_argument("role", choices=("orchestrator", "writer"))
    hsub.add_parser("guard-write", help="PreToolUse(Write|Edit) guard; exits 2 to block the write")
    p = hsub.add_parser("stop-failure", help="StopFailure handler: record an API failure category; always exits 0")
    p.add_argument("category")


# --- detect -----------------------------------------------------------------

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


# --- hook ---------------------------------------------------------------------

EXIT_BLOCK = 2  # Claude Code: PreToolUse hook'u 2 ile çıkarsa araç çağrısı engellenir


def _read_hook_input(limit: int = 5_000_000) -> dict:
    """Hook JSON'unu stdin'den UTF-8 olarak okur.

    Metin modunda okumak Windows'ta yerel kod sayfasını kullanır ve ASCII dışı
    yol içeren girdiyi bozar; bu yüzden baytlar okunup UTF-8 çözülür.
    """
    stream = getattr(sys.stdin, "buffer", None)
    raw = stream.read(limit) if stream is not None else sys.stdin.read(limit)
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    data = json.loads(text) if text.strip() else {}
    return data if isinstance(data, dict) else {}


def cmd_hook(args: argparse.Namespace) -> int:
    cmd = args.hook_command
    if cmd == "guard-bash":
        return _hook_guard_bash(args.role)
    if cmd == "guard-write":
        return _hook_guard_write()
    # Aşağıdaki işleyiciler gözlem amaçlıdır: asla engellemez, her zaman 0 döner.
    try:
        data = _read_hook_input()
        if cmd == "post-agent":
            _post_agent(data)
        elif cmd == "stop-failure":
            _stop_failure(data, args.category)
        else:
            _subagent_stop(data)
    except Exception as exc:  # noqa: BLE001 - gözlem hook'u oturumu asla bozmamalı
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _hook_guard_bash(role: str) -> int:
    try:
        data = _read_hook_input()
        command = (data.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            return EXIT_OK
        check_bash(role, command)
    except Denied as exc:
        print(f"AgentNexus guard ({role}): {exc}", file=sys.stderr)
        return EXIT_BLOCK
    except Exception as exc:  # noqa: BLE001
        if role == "orchestrator":
            # İzin listesi: denetlenemeyen komut çalıştırılmaz (kapalı-başarısız).
            print(f"AgentNexus guard (orchestrator): could not check the command ({exc}); blocked",
                  file=sys.stderr)
            return EXIT_BLOCK
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _hook_guard_write() -> int:
    try:
        data = _read_hook_input()
        tool_input = data.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("notebook_path")
        cwd = data.get("cwd")
        if not isinstance(file_path, str) or not isinstance(cwd, str):
            return EXIT_OK
        root = find_project_root(Path(cwd))
        scopes: list[str] | None = None
        if root is not None:
            try:
                active = [t for t in TaskStore(root).load().active() if t.writes]
                if active:
                    scopes = sorted({s for t in active for s in t.write_scopes()})
            except (TaskError, OSError, ValueError) as exc:
                # Görev deposu okunamıyorsa kapsam zorlanamaz; durum dosyası ve
                # proje dışı kuralları yine uygulanır.
                print(f"agentnexus hook: task store unreadable ({exc}); scope not enforced", file=sys.stderr)
        check_write(file_path, Path(cwd), root, scopes)
    except Denied as exc:
        print(f"AgentNexus guard (write): {exc}", file=sys.stderr)
        return EXIT_BLOCK
    except Exception as exc:  # noqa: BLE001
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _subagent_stop(data: dict) -> None:
    agent_type = data.get("agent_type")
    transcript = data.get("agent_transcript_path")
    cwd = data.get("cwd")
    if not (isinstance(agent_type, str) and agent_type.startswith("nexus-")):
        return
    if not (isinstance(transcript, str) and isinstance(cwd, str)):
        return
    root = find_project_root(Path(cwd))
    if root is None:
        return  # başlatılmamış proje: hiçbir şey yazma
    path = Path(transcript)
    agent_id = str(data.get("agent_id") or path.stem.removeprefix("agent-"))
    events, _ = metrics.load_events(root)
    if any(e.get("agent_id") == agent_id for e in events if e.get("event") == "agent_invocation"):
        return
    if not path.is_file():
        return
    configured = metrics.configured_models(root, claude_home())
    metrics.import_transcript(root, path, agent_type=agent_type, agent_id=agent_id,
                              session=data.get("session_id"), configured=configured)


_API_ERROR_TEXT = "terminated early due to an API error"


def _post_agent(data: dict) -> None:
    """PostToolUse(Agent) ya da Stop: oturumun bitmiş nexus-* alt ajanlarını içe alır.

    Claude Code 2.1.332'de skill'e özel SubagentStop hook'u kaydediliyor ama
    tetiklenmiyor (canlı doğrulandı); skill'e özel PostToolUse ve Stop çalışıyor.
    Arka planda başlatılmış bir orkestratör PostToolUse anında bitmemiş olabilir;
    tur sonundaki Stop onu yakalar.
    """
    if data.get("tool_name") != "Agent" and data.get("hook_event_name") not in ("Stop", "SubagentStop"):
        return
    transcript, cwd = data.get("transcript_path"), data.get("cwd")
    if not (isinstance(transcript, str) and isinstance(cwd, str)):
        return
    root = find_project_root(Path(cwd))
    if root is None:
        return
    # Belgelenmiş hata metni: yedek zinciri olmayan alt ajan API hatasıyla sonlanınca
    # üst oturum bu metni görür. Yapılandırılmış bir alan belgelenmemiştir.
    response = data.get("tool_response")
    if isinstance(response, dict):
        agent_type = response.get("agentType")
        content = json.dumps(response.get("content"))[:20000]
        if isinstance(agent_type, str) and agent_type.startswith("nexus-") and _API_ERROR_TEXT in content:
            metrics.record(root, "agent_failure", agent=agent_type, category="api_error",
                           session=data.get("session_id"), source="agent-tool-result",
                           resolved_model=response.get("resolvedModel"))
    session_dir = Path(transcript).with_suffix("")
    if not (session_dir / "subagents").is_dir():
        return
    configured = metrics.configured_models(root, claude_home())
    metrics.import_session(root, session_dir, configured=configured, only_finished=True)


_FAILURE_CATEGORIES = frozenset({"rate_limit", "server_error", "model_not_found", "billing_error",
                                 "authentication_failed", "unknown"})


def _stop_failure(data: dict, category: str) -> None:
    """StopFailure: tur bir API hatasıyla bitti. Kategori hook eşleştiricisinden gelir."""
    cwd = data.get("cwd")
    if not isinstance(cwd, str):
        return
    root = find_project_root(Path(cwd))
    if root is None:
        return
    metrics.record(root, "api_failure", category=category if category in _FAILURE_CATEGORIES else "unknown",
                   session=data.get("session_id"), agent=data.get("agent_type"), source="stop-failure-hook")
