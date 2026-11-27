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
from agentnexus.profiles import (
    FALLBACK_CHAIN,
    ORCHESTRATOR,
    ORCHESTRATOR_MODELS,
    CUSTOM_BASE,
    is_valid_model,
    model_family,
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

    p_hook = sub.add_parser("hook", help="handlers for Claude Code hooks (always exit 0)")
    hsub = p_hook.add_subparsers(dest="hook_command", required=True)
    hsub.add_parser("post-agent", help="PostToolUse(Agent) handler: import finished nexus-* subagents of the "
                                       "session (reads hook JSON on stdin)")
    hsub.add_parser("subagent-stop", help="SubagentStop handler for user-configured hooks (reads hook JSON on stdin)")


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
        return EXIT_OK

    # use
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
              "or for your approval (agentnexus task review ID --reviewer user ...).")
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

def cmd_hook(args: argparse.Namespace) -> int:
    """Hook işleyicisi: asla engellemez, asla 0 dışında çıkmaz."""
    if args.hook_command == "post-agent":
        return _hook_post_agent()
    try:
        raw = sys.stdin.read(1_000_000)
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return EXIT_OK
        agent_type = data.get("agent_type")
        transcript = data.get("agent_transcript_path")
        cwd = data.get("cwd")
        if not (isinstance(agent_type, str) and agent_type.startswith("nexus-")):
            return EXIT_OK
        if not (isinstance(transcript, str) and isinstance(cwd, str)):
            return EXIT_OK
        root = find_project_root(Path(cwd))
        if root is None:
            return EXIT_OK  # başlatılmamış proje: hiçbir şey yazma
        path = Path(transcript)
        agent_id = str(data.get("agent_id") or path.stem.removeprefix("agent-"))
        events, _ = metrics.load_events(root)
        if any(e.get("agent_id") == agent_id for e in events if e.get("event") == "agent_invocation"):
            return EXIT_OK
        if not path.is_file():
            return EXIT_OK
        configured = metrics.configured_models(root, claude_home())
        metrics.import_transcript(root, path, agent_type=agent_type, agent_id=agent_id,
                                  session=data.get("session_id"), configured=configured)
    except Exception as exc:  # noqa: BLE001 - hook asla oturumu bozmamalı
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _hook_post_agent() -> int:
    """PostToolUse(Agent): oturumun bitmiş nexus-* alt ajanlarını (iç içe olanlar dahil) içe alır.

    Claude Code 2.1.332'de skill'e özel SubagentStop hook'u kaydediliyor ama
    tetiklenmiyor (canlı doğrulandı); skill'e özel PostToolUse ise ana oturumda
    tetikleniyor. Bu yüzden /nexus bu işleyiciyi kullanır.
    """
    try:
        raw = sys.stdin.read(5_000_000)
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return EXIT_OK
        # PostToolUse(Agent) ya da tur sonu (Stop): arka planda başlatılmış bir
        # orkestratör PostToolUse anında henüz bitmemiş olabilir; Stop onu yakalar.
        if data.get("tool_name") != "Agent" and data.get("hook_event_name") not in ("Stop", "SubagentStop"):
            return EXIT_OK
        transcript, cwd = data.get("transcript_path"), data.get("cwd")
        if not (isinstance(transcript, str) and isinstance(cwd, str)):
            return EXIT_OK
        root = find_project_root(Path(cwd))
        if root is None:
            return EXIT_OK
        session_dir = Path(transcript).with_suffix("")
        if not (session_dir / "subagents").is_dir():
            return EXIT_OK
        configured = metrics.configured_models(root, claude_home())
        metrics.import_session(root, session_dir, configured=configured, only_finished=True)
    except Exception as exc:  # noqa: BLE001 - hook asla oturumu bozmamalı
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK
