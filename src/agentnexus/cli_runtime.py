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

EXIT_OK, EXIT_ERROR, EXIT_UNAVAILABLE, EXIT_BUSY = 0, 1, 7, 8
MEMORY_LOCK_RELPATH = ".agentnexus/memory.lock"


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
    p.add_argument("role", choices=("orchestrator", "writer", "session"))
    hsub.add_parser("guard-write", help="PreToolUse(Write|Edit) guard; exits 2 to block the write")
    hsub.add_parser("guard-read", help="PreToolUse(Read|Grep|Glob): point a writer agent's reads at its task "
                                       "workspace; never blocks")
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
    if cmd == "guard-read":
        return _hook_guard_read()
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


_KEEP_ALIVE_EVERY = 300  # saniye
GUARD_STATE_NAME = "guard-state.json"


def guard_state_path(root: Path) -> Path:
    from agentnexus import state
    return state.state_dir(root) / GUARD_STATE_NAME

# İz her koruyucu çağrısında (saniyede en fazla bir kez) tazelenir. Daha seyrek
# tazelemek, önceki görevin izinden hemen sonra başlayan görevde "hook gözlenmedi"
# yanlış sonucunu veriyordu (canlı doğrulamada görüldü).
_GUARD_MARK_EVERY = 1  # saniye


def mark_guard(root: Path | None, session_id, kind: str, agent_type=None, effort=None) -> None:
    """Koruyucu hook'un bu oturumda GERÇEKTEN çalıştığının izi.

    Claude Code ajan hook'larını her kipte çalıştırmaz; AgentNexus bunu ancak
    hook çalıştığında bıraktığı bu izden bilebilir. `task complete` izi arar:
    yoksa zorlama yapılmamış demektir ve bu sessizce geçilmez.
    En iyi çaba: hata araç çağrısını etkilemez.
    """
    if root is None or not isinstance(session_id, str) or not session_id:
        return
    try:
        from agentnexus.tasks import iso, now_utc, parse_iso
        path = guard_state_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        now = now_utc()
        state: dict = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            state = loaded if isinstance(loaded, dict) else {}
        sessions = state.setdefault("sessions", {})
        entry = sessions.get(session_id) if isinstance(sessions.get(session_id), dict) else None
        label = f"{kind}:{agent_type}" if isinstance(agent_type, str) else kind
        if entry and label in entry.get("seen", []) and \
                (now - parse_iso(entry["last"])).total_seconds() < _GUARD_MARK_EVERY:
            return
        with file_lock(path.parent / "guard.lock", timeout=1.0):
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                state = loaded if isinstance(loaded, dict) else {}
            sessions = state.setdefault("sessions", {})
            entry = sessions.get(session_id) if isinstance(sessions.get(session_id), dict) else {"first": iso(now),
                                                                                              "seen": []}
            entry["last"] = iso(now)
            if label not in entry["seen"]:
                entry["seen"] = (entry["seen"] + [label])[-40:]
            # Etiket başına son zaman: hangi AJANIN korunduğu ayrı ayrı bilinir (ana oturum
            # becerisinin hook'u, ajanların hook'u çalışmış sayılmaz).
            labels = entry.get("labels") if isinstance(entry.get("labels"), dict) else {}
            labels[label] = iso(now)
            entry["labels"] = dict(sorted(labels.items(), key=lambda kv: kv[1])[-40:])
            level = effort.get("level") if isinstance(effort, dict) else effort
            if isinstance(level, str) and isinstance(agent_type, str):
                efforts = entry.get("effort") if isinstance(entry.get("effort"), dict) else {}
                efforts[agent_type] = level[:16]
                entry["effort"] = efforts
            sessions[session_id] = entry
            for old in sorted(sessions, key=lambda k: sessions[k].get("last", ""))[:-50]:
                del sessions[old]  # en fazla 50 oturum tut
            atomic_write_text(path, json.dumps(state, indent=1) + "\n")
    except Exception:  # noqa: BLE001
        return


def guards_observed(root: Path, session: str | None, since: str | None) -> bool:
    """Bu oturumda, `since` anından beri bir AJAN koruyucu hook'u çalıştı mı?

    Yalnız ana oturum becerisinin hook'u (`…-session`, ajan türü yok) yeterli
    sayılmaz: o, yazan ajanların kapsam/komut kısıtlarının uygulandığını göstermez.
    """
    if not session:
        return False
    try:
        state = json.loads(guard_state_path(root).read_text(encoding="utf-8"))
        entry = state["sessions"][session]
        labels = entry.get("labels")
        if isinstance(labels, dict):
            return any(":" in label and (since is None or at >= since) for label, at in labels.items())
        return bool(entry.get("last")) and (since is None or entry["last"] >= since)  # v0.2.x izi
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _keep_alive(root: Path | None, session_id) -> None:
    """Bir ajanın araç çağrısı canlılık kanıtıdır: o oturumun aktif görevlerinin
    nabzını (en fazla 5 dakikada bir) tazeler. Böylece nabız atamayan (Bash'i
    olmayan) ya da atmayı unutan ajanların görevi "kesintiye uğramış" görünmez.
    En iyi çaba: hiçbir hata araç çağrısını etkilemez.
    """
    if root is None or not isinstance(session_id, str) or not session_id:
        return
    try:
        from agentnexus.tasks import now_utc, parse_iso
        store = TaskStore(root, lock_timeout=1.0)
        now = now_utc()
        due = [t.id for t in store.load().active()
               if t.session == session_id
               and (not t.heartbeat_at or (now - parse_iso(t.heartbeat_at)).total_seconds() > _KEEP_ALIVE_EVERY)]
        if not due:
            return
        with store.transaction() as board:
            for task_id in due:
                task = board.tasks.get(task_id)
                if task is not None and task.session == session_id:
                    board._touch(task, now)
    except Exception:  # noqa: BLE001
        return


# --- çalışma alanı ve ajan sahipliği (hook tarafı) --------------------------------

def _hook_json(updated_input: dict, allow: bool = False) -> None:
    """Araç girdisini yeniden yazar. `allow`: çağrıyı ayrıca otomatik onaylar (yalnız orkestratörün
    izin listesinden geçmiş komutları için). İzin kararı verilmezse kullanıcının normal izin akışı sürer."""
    out: dict = {"hookEventName": "PreToolUse", "updatedInput": updated_input}
    if allow:
        out["permissionDecision"] = "allow"
    print(json.dumps({"hookSpecificOutput": out}))


def _workspace_of_path(root: Path, target: Path) -> tuple[str, Path] | None:
    """Hedef bir görev çalışma alanının içindeyse (görev adı, çalışma alanı kökü)."""
    from agentnexus import state
    base = (root / ".agentnexus" / state.WORKTREES_DIRNAME).resolve()
    try:
        rel = target.resolve().relative_to(base)
    except ValueError:
        return None
    if not rel.parts:
        return None
    return rel.parts[0], base / rel.parts[0]


def _ws(task) -> Path | None:
    ws = task.workspace
    if isinstance(ws, dict) and ws.get("mode") == "worktree" and ws.get("path") and not ws.get("removed"):
        return Path(ws["path"])
    return None


def _role(agent_type) -> str | None:
    return agent_type.removeprefix("nexus-") if isinstance(agent_type, str) else None


def _agent_task(root: Path, data: dict, target: Path | None = None, claim: bool = True):
    """Bu araç çağrısını yapan ajanın görevi (yoksa None) — gerekirse görevi ajana bağlar.

    Sıra: (1) hedef yol bir görev çalışma alanındaysa o görev; (2) ajanın bu turda
    zaten üstlendiği görev; (3) oturumda, rolüne uygun ve henüz üstlenilmemiş TEK
    görev. Belirsizse (ör. aynı role iki paralel görev) None döner: ilk yola özgü
    çağrı belirler. Başka bir ajan örneğinin görevi `Denied` verir.
    """
    agent_id, session = data.get("agent_id"), data.get("session_id")
    if not isinstance(agent_id, str) or not agent_id:
        return None  # ana oturum ya da kimlik vermeyen ortam: v0.2.x oturum kuralı geçerli
    store = TaskStore(root, lock_timeout=2.0)
    board = store.load()
    mine = [t for t in board.active() if t.writes and (not session or t.session in (None, session))]
    chosen = None
    hit = _workspace_of_path(root, target) if target is not None else None
    if hit is not None:
        chosen = next((t for t in mine if t.id == hit[0]), None)
        if chosen is None:
            raise Denied(f"{hit[1]} is not the workspace of a task that is active in this session")
    if chosen is None:
        held = board.claimed_by(agent_id)
        if len(held) == 1:
            return held[0]
        if not held:
            role = _role(data.get("agent_type"))
            free = [t for t in mine if board.current_claim(t) is None
                    and (t.agent == role or (t.attempts and t.attempts[-1].get("agent") == role))]
            if len(free) == 1:
                chosen = free[0]
    if chosen is None:
        return None
    current = board.current_claim(chosen)
    if current is not None and current.get("agent_id") == agent_id:
        return chosen
    if not claim and current is None:
        return chosen
    from agentnexus.tasks import now_utc
    try:
        with store.transaction(f"claim {chosen.id}") as locked:
            task, _ = locked.claim(chosen.id, agent_id=agent_id, agent_type=data.get("agent_type"),
                                   session=session, now=now_utc())
    except TaskError as exc:
        raise Denied(str(exc)) from exc
    return task


def _hook_guard_bash(role: str) -> int:
    try:
        data = _read_hook_input()
        tool_input = data.get("tool_input") or {}
        command = tool_input.get("command")
        if not isinstance(command, str):
            return EXIT_OK
        cwd = Path(data["cwd"]) if isinstance(data.get("cwd"), str) else None
        root = find_project_root(cwd) if cwd is not None else None
        _keep_alive(root, data.get("session_id"))
        mark_guard(root, data.get("session_id"), f"bash-{role}", data.get("agent_type"), data.get("effort"))
        if role == "session":
            check_bash(role, command, cwd, root)
            return EXIT_OK
        if role == "orchestrator":
            check_bash(role, command, cwd, root)
            agent_id = data.get("agent_id")
            if isinstance(agent_id, str) and agent_id and "agentnexus" in command:
                # Kimlik hook girdisinden gelir; CLI günlüğe "kim yaptı"yı böyle yazar. Komut izin
                # listesinden geçti: ayrıca onay istemeden çalışır.
                import shlex
                prefix = f"export AGENTNEXUS_AGENT_ID={shlex.quote(agent_id)}"
                if isinstance(data.get("agent_type"), str):
                    prefix += f" AGENTNEXUS_AGENT_TYPE={shlex.quote(data['agent_type'])}"
                _hook_json({**tool_input, "command": f"{prefix}; {command}"}, allow=True)
            return EXIT_OK
        # Yazan ajan: önce genel yasaklar, sonra (varsa) görev çalışma alanı.
        task = None
        workspace = None
        if root is not None:
            import re
            import shlex
            lead = re.match(r"\s*cd\s+(\"[^\"]+\"|'[^']+'|\S+)\s*(?:&&|;)", command)
            target = None
            if lead:
                raw = lead.group(1).strip("\"'")
                target = Path(raw) if Path(raw).is_absolute() else (cwd / raw if cwd else None)
            try:
                task = _agent_task(root, data, target)
            except (OSError, ValueError, TaskError) as exc:
                print(f"agentnexus hook: task store unreadable ({exc}); workspace not enforced", file=sys.stderr)
            workspace = _ws(task) if task is not None else None
        check_bash(role, command, cwd, root, in_workspace=workspace is not None)
        if workspace is not None and workspace.is_dir():
            stripped = command.lstrip()
            inside = False
            if lead and target is not None:
                try:
                    target.resolve().relative_to(workspace.resolve())
                    inside = True
                except ValueError:
                    inside = False
            if not inside and not stripped.startswith("agentnexus "):
                # Komut görevin çalışma alanında koşar; kullanıcının izin akışı değişmez.
                _hook_json({**tool_input, "command": f"cd {shlex.quote(str(workspace))} && {command}"})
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
        # Proje kökü: oturumun cwd'sinden, bulunamazsa HEDEF dosyanın konumundan aranır
        # (oturum proje kökünün üstünde bir dizinde açılmış olabilir).
        raw_target = Path(file_path)
        target = raw_target if raw_target.is_absolute() else Path(cwd) / raw_target
        root = find_project_root(Path(cwd)) or find_project_root(target.parent)
        scopes: list[str] | None = None
        workspace_root: Path | None = None
        redirect: str | None = None
        if root is not None:
            _keep_alive(root, data.get("session_id"))
            mark_guard(root, data.get("session_id"), "write", data.get("agent_type"))
            try:
                hit = _workspace_of_path(root, target)
                if hit is not None and hit[0].startswith("_"):
                    raise Denied("that directory is AgentNexus's own integration checkout; work in your task "
                                 "workspace")
                task = _agent_task(root, data, target)
                active = [t for t in TaskStore(root).load().active() if t.writes]
                # Hook girdisi oturumu söyler: başka bir terminalin (oturumun) görev kapsamı bu
                # ajana yazma izni vermez. Oturuma ait görev bulunamazsa tüm aktif görevlere düşülür.
                session_id = data.get("session_id")
                mine = [t for t in active if session_id and t.session == session_id] or active
                if hit is not None:
                    owner = next((t for t in mine if t.id == hit[0]), None)
                    if owner is None:
                        raise Denied(f"{hit[1]} is not the workspace of a task that is active in this session")
                    workspace_root, scopes = hit[1], owner.write_scopes()
                elif task is not None and _ws(task) is not None:
                    # Ajanın görevi kendi çalışma alanında: ana proje dizinine yazmak işi karıştırırdı.
                    try:
                        rel = target.resolve().relative_to(root.resolve())
                        redirect = str(_ws(task) / rel)
                    except ValueError:
                        redirect = None
                    scopes = []
                elif task is not None:
                    scopes = task.write_scopes()   # ajanın kendi görevinin kapsamı (ortak ağaç)
                else:
                    shared = [t for t in mine if _ws(t) is None]
                    if shared:
                        scopes = sorted({s for t in shared for s in t.write_scopes()})
                    elif mine:
                        scopes = []                 # yalnız worktree görevleri var: ana ağaca yazılmaz
            except (TaskError, OSError, ValueError) as exc:
                # Görev deposu okunamıyorsa kapsam zorlanamaz; durum dosyası ve
                # proje dışı kuralları yine uygulanır.
                print(f"agentnexus hook: task store unreadable ({exc}); scope not enforced", file=sys.stderr)
        try:
            check_write(file_path, Path(cwd), root, scopes, workspace_root)
        except Denied as exc:
            if redirect is not None and "outside the declared file scope" in str(exc):
                raise Denied(f"this task works in its own workspace, not in the main project directory. Write "
                             f"to {redirect} instead") from exc
            raise
    except Denied as exc:
        print(f"AgentNexus guard (write): {exc}", file=sys.stderr)
        return EXIT_BLOCK
    except Exception as exc:  # noqa: BLE001
        print(f"agentnexus hook: {exc}", file=sys.stderr)
    return EXIT_OK


def _hook_guard_read() -> int:
    """Yazan ajanın Read/Grep/Glob çağrılarını görev çalışma alanına yönlendirir. Asla engellemez.

    Ajanın çalışma dizini ana proje dizinidir; yol verilmeyen aramalar ve ana ağaca
    göreli yollar, ajanın kendi çalışma alanındaki karşılığına çevrilir. Böylece ajan,
    kendi yaptığı değişiklikleri ve bağımlı olduğu bütünleşmiş işi görür.
    """
    try:
        data = _read_hook_input()
        cwd = data.get("cwd")
        tool_input = data.get("tool_input")
        if not isinstance(cwd, str) or not isinstance(tool_input, dict):
            return EXIT_OK
        root = find_project_root(Path(cwd))
        if root is None:
            return EXIT_OK
        mark_guard(root, data.get("session_id"), "read", data.get("agent_type"))
        raw = tool_input.get("file_path") or tool_input.get("path")
        target = None
        if isinstance(raw, str) and raw:
            target = Path(raw) if Path(raw).is_absolute() else Path(cwd) / raw
        task = _agent_task(root, data, target, claim=False)
        workspace = _ws(task) if task is not None else None
        if workspace is None or not workspace.is_dir():
            return EXIT_OK
        resolved_root, resolved_ws = root.resolve(), workspace.resolve()
        updated = dict(tool_input)
        changed = False
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if value is None and key == "path" and data.get("tool_name") in ("Grep", "Glob"):
                updated[key], changed = str(workspace), True
                continue
            if not isinstance(value, str) or not value:
                continue
            path = (Path(value) if Path(value).is_absolute() else Path(cwd) / value).resolve()
            try:
                rel = path.relative_to(resolved_root)
            except ValueError:
                continue
            if rel.parts and rel.parts[0] == ".agentnexus":
                continue  # paketler, bellek notları ve çalışma alanlarının kendisi yerinde okunur
            try:
                path.relative_to(resolved_ws)
                continue
            except ValueError:
                pass
            updated[key], changed = str(workspace / rel), True
        if changed:
            _hook_json(updated)
    except Exception as exc:  # noqa: BLE001 - okuma yönlendirmesi oturumu asla bozmamalı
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


# --- config / memory / review packet -------------------------------------------

MEMORY_NOTES = {"progress": "progress.md", "decisions": "decisions.md", "test-results": "test-results.md"}
# `config set` ile değiştirilebilen ayarlar (kullanıcının kararı; ajanlar bu komutu çalıştıramaz).
SETTABLE = ("integration.apply", "workspace.mode", "workspace.cleanup")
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
        with file_lock(safe_join(project, MEMORY_LOCK_RELPATH)):
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw[section] = {**(raw.get(section) or {}), key: args.value}
            validate_settings(raw)  # geçersiz değer yazılmadan reddedilir
            atomic_write_text(safe_join(project, f".agentnexus/{CONFIG_FILENAME}"), json.dumps(raw, indent=2) + "\n")
        metrics.record(project, "config_changed", key=args.key, value=args.value,
                       session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
        print(f"{args.key} = {args.value}")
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
    lines = [f"# Review packet {task.id}", "",
             f"- Title: {task.title}", f"- Agent: {task.agent or '-'}  Priority: {task.priority}  "
             f"Kind: {task.kind}  Round: {task.epoch}  State: {task.state}",
             f"- Declared files: {', '.join(task.files) or '(none declared)'}",
             f"- Content reviewed: {fingerprint(project, task) or 'not available'}"
             + (" (git tree of the task commit)" if ws else " (hash of the declared files)"),
             f"- Read the changed files under: `{base_dir}`", ""]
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
    filesystem = {"denyWrite": [str(root / ".claude"), str(root / ".git" / "hooks"),
                                str(userauth.user_dir() / "approval.json")]}
    if state.location(root) == "user":
        filesystem["allowWrite"] = [str(state.state_dir(root))]
    print(json.dumps({"sandbox": {"enabled": True, "filesystem": filesystem}}, indent=2))
    return EXIT_OK
