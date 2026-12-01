"""`agentnexus task …` alt komutları: görev grafiği, kapılar, onarım, kurtarma."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from agentnexus import gates, metrics
from agentnexus.fsutil import atomic_write_text, safe_join
from agentnexus.memory import MEMORY_DIRNAME
from agentnexus.settings import PRIORITIES, SEVERITIES, load_settings
from agentnexus.tasks import (
    ACTIVE,
    FAILED,
    STATES,
    AttemptBudgetError,
    AttemptLimitError,
    Board,
    ConflictError,
    GateError,
    Task,
    TaskError,
    TaskStore,
    now_utc,
)
from agentnexus.verify import VerifyError, run_verification

# 2 argparse kullanım hatasıdır; dosya çakışması ondan ayrı tutulur.
EXIT_OK, EXIT_ERROR, EXIT_GATE, EXIT_LIMIT, EXIT_TESTS_FAILED, EXIT_CONFLICT, EXIT_INTEGRATION = 0, 1, 3, 4, 5, 6, 7

BOARD_RELPATH = f"{MEMORY_DIRNAME}/memory/task-board.md"
SESSION_ENV = ("AGENTNEXUS_SESSION", "CLAUDE_CODE_SESSION_ID")


def default_session() -> str | None:
    for name in SESSION_ENV:
        value = os.environ.get(name, "").strip()
        if value:
            return value[:128]
    return None


# --- argüman ayrıştırma -----------------------------------------------------

def add_task_parser(sub: argparse._SubParsersAction) -> None:
    p_task = sub.add_parser("task", help="persistent task graph, quality gates and recovery")
    tsub = p_task.add_subparsers(dest="task_command", required=True)

    def common(p: argparse.ArgumentParser, json_flag: bool = True) -> argparse.ArgumentParser:
        p.add_argument("--project-dir", type=Path, default=None,
                       help="project root (default: nearest AgentNexus project above the current directory)")
        p.add_argument("--session", default=None,
                       help="session id (default: $AGENTNEXUS_SESSION, then $CLAUDE_CODE_SESSION_ID)")
        if json_flag:
            p.add_argument("--json", action="store_true", help="machine-readable output")
        return p

    p = common(tsub.add_parser("add", help="add a task (idempotent with --key)"))
    p.add_argument("title")
    p.add_argument("--agent", help="specialist role, e.g. developer or nexus-developer")
    p.add_argument("--priority", choices=PRIORITIES, default="normal")
    p.add_argument("--depends", action="append", default=[], metavar="TASK_ID")
    p.add_argument("--files", action="append", default=[], metavar="PATH",
                   help="file or directory this task may modify (repeatable)")
    p.add_argument("--description", default="")
    p.add_argument("--key", help="dedupe key: adding the same key again returns the existing task")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--significant", dest="significant", action="store_true", default=None)
    g.add_argument("--not-significant", dest="significant", action="store_false")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--tests", dest="requires_tests", action="store_true", default=None)
    g.add_argument("--no-tests", dest="requires_tests", action="store_false")
    p.add_argument("--fixes", action="append", default=[], metavar="TASK_ID:FINDING_ID",
                   help="a finding of ANOTHER task that this task corrects, e.g. T-0001:F-3 (repeatable); it is "
                        "closed, with this task's evidence, when this task completes")
    p.add_argument("--kind", choices=("change", "fix"), default=None,
                   help="fix = bug fix: completion needs a failing run recorded before the passing one "
                        "(default: fix for the debugger role, otherwise change)")

    p = common(tsub.add_parser("list", help="list tasks"))
    p.add_argument("--state", choices=STATES, action="append", default=[])

    p = common(tsub.add_parser("show", help="show one task with evidence and history"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("next", help="ready tasks; --parallel gives a conflict-free batch"))
    p.add_argument("--parallel", action="store_true")
    p.add_argument("--limit", type=int, default=None)

    common(tsub.add_parser("graph", help="dependency order and parallel waves"))

    p = common(tsub.add_parser("start", help="start one pending task (refuses duplicates and file conflicts)"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("begin", help="start tasks in one call: workspace, baseline run for fixes, task "
                                             "packet. Without ids: the conflict-free ready batch"))
    p.add_argument("task_ids", nargs="*")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--timeout", type=float, default=1200.0)

    p = common(tsub.add_parser("finish", help="finish tasks in one call: commit, test (if needed), gates, "
                                              "integration, completion"))
    p.add_argument("task_ids", nargs="+")
    p.add_argument("--timeout", type=float, default=1200.0)

    p = common(tsub.add_parser("sync", help="merge the integrated work into a task's branch (to resolve a "
                                            "conflict)"), json_flag=False)
    p.add_argument("task_id")

    p = common(tsub.add_parser("waive", help="record why a requirement does not apply to a task"))
    p.add_argument("task_id")
    p.add_argument("--reproduction", action="store_true", required=True,
                   help="the bug cannot be reproduced by a failing test")
    p.add_argument("--reason", required=True)

    p = common(tsub.add_parser("move", help="change task state (not to completed)"))
    p.add_argument("task_id")
    p.add_argument("state", choices=[s for s in STATES if s != "completed"])
    p.add_argument("--note", default="")
    p.add_argument("--force", action="store_true", help="also move a task that another live session owns")

    p = common(tsub.add_parser("heartbeat", help="mark an active task as still being worked on"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("depends", help="replace a task's dependencies (cycle-checked)"))
    p.add_argument("task_id")
    p.add_argument("depends_on", nargs="*")
    p.add_argument("--clear", action="store_true", help="remove all dependencies (required to pass none)")

    p = common(tsub.add_parser("verify", help="run the test command and record executed evidence"))
    p.add_argument("task_id")
    # Varsayılan, "kesinti" eşiğinin (30 dk) altında tutulur.
    p.add_argument("--timeout", type=float, default=1200.0)
    # Doğrulama komutu `--` ayracından sonra gelir; cli.main bunu ayrıştırmadan
    # önce ayırır (argparse REMAINDER, kimlikten sonraki seçenekleri de yutuyordu).
    p.set_defaults(cmd=[])

    p = common(tsub.add_parser("review", help="record an independent review verdict"))
    p.add_argument("task_id")
    p.add_argument("--reviewer", required=True,
                   help="reviewer, security or orchestrator (your own approval: 'agentnexus task approve')")
    p.add_argument("--verdict", required=True, choices=("approve", "changes-requested"))
    p.add_argument("--summary", default="")

    p = common(tsub.add_parser("approve", help="YOUR approval, given interactively in your own terminal"),
               json_flag=False)
    p.add_argument("task_id")
    p.add_argument("--verdict", choices=("approve", "changes-requested"), default="approve")
    p.add_argument("--summary", default="")

    p = common(tsub.add_parser("verify-approval", help="verify independent review decisions and orchestrator "
                                                       "approvals from the Claude Code session transcript"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("scope", help="widen a task's declared file scope (conflict-checked)"))
    p.add_argument("task_id")
    p.add_argument("--add", action="append", default=[], metavar="PATH", required=True)

    p = common(tsub.add_parser("packet", help="write a review packet (changed files, diff, test evidence) "
                                              "for read-only reviewers"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("finding", help="record a review/audit finding"))
    p.add_argument("task_id")
    p.add_argument("--severity", required=True, choices=SEVERITIES)
    p.add_argument("--summary", required=True)
    p.add_argument("--agent", default=None)

    p = common(tsub.add_parser("resolve", help="resolve a finding"))
    p.add_argument("task_id")
    p.add_argument("finding_id")
    p.add_argument("--note", required=True)
    p.add_argument("--by", default=None, metavar="TASK_ID",
                   help="the completed corrective task that fixed it (required when the finding's task is "
                        "already completed)")

    p = common(tsub.add_parser("attempt", help="record a correction attempt (bounded)"))
    p.add_argument("task_id")
    p.add_argument("--agent", default=None)
    p.add_argument("--note", default="")

    p = common(tsub.add_parser("gates", help="evaluate quality gates without completing"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("complete", help="complete a task if all quality gates pass"))
    p.add_argument("task_id")

    p = common(tsub.add_parser("fail", help="mark a task failed"))
    p.add_argument("task_id")
    p.add_argument("--reason", required=True)

    p = common(tsub.add_parser("reopen", help="reopen a completed or failed task"))
    p.add_argument("task_id")
    p.add_argument("--reason", required=True)

    p = common(tsub.add_parser("recover", help="detect interrupted tasks; --apply returns them to pending"))
    p.add_argument("--apply", action="store_true", help="actually recover (default: report only)")
    p.add_argument("--ids", nargs="*", default=None, help="recover only these task ids")
    p.add_argument("--stale-minutes", type=int, default=None)
    p.add_argument("--all-active", action="store_true",
                   help="also list active tasks of the current session (they may predate a /clear or resume)")
    p.add_argument("--force", action="store_true",
                   help="with --apply --ids: also take over tasks active in another live session")


# --- çıktı yardımcıları -----------------------------------------------------

def _summary(t: Task) -> dict:
    return {
        "id": t.id,
        "title": t.title,
        "state": t.state,
        "agent": t.agent,
        "priority": t.priority,
        "depends_on": t.depends_on,
        "files": t.files,
        "attempts": len(t.attempts),
        "blocked_reason": t.blocked_reason,
    }


def _line(t: Task) -> str:
    deps = f" <- {','.join(t.depends_on)}" if t.depends_on else ""
    agent = f" @{t.agent}" if t.agent else ""
    extra = f"  [{t.blocked_reason}]" if t.blocked_reason else ""
    return f"  {t.id} {t.state:<9} {t.priority:<8} {t.title}{agent}{deps}{extra}"


def json_text(data) -> str:
    """Okunur (UTF-8) JSON; konsol kodlayamıyorsa ASCII-güvenli JSON.

    `backslashreplace` JSON için geçersiz `\\xNN` kaçışları üretir; makine-okunur
    çıktı her kod sayfasında geçerli JSON kalmalıdır (ör. Windows cp1252).
    """
    text = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        text.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        text = json.dumps(data, indent=2, ensure_ascii=True)
    return text


def _emit(args: argparse.Namespace, data, text: str) -> None:
    if getattr(args, "json", False):
        print(json_text(data))
    else:
        print(text)


def render_board(board: Board) -> str:
    lines = [
        "# Task Board",
        "",
        "<!-- Generated by AgentNexus from .agentnexus/tasks.json after every change. "
        "Do not edit; use 'agentnexus task'. -->",
        "",
    ]
    for state in STATES:
        tasks = [t for t in board.tasks.values() if t.state == state]
        if not tasks:
            continue
        lines.append(f"## {state} ({len(tasks)})")
        for t in tasks:
            deps = f" (after {', '.join(t.depends_on)})" if t.depends_on else ""
            agent = f" — nexus-{t.agent}" if t.agent else ""
            lines.append(f"- {t.id} [{t.priority}] {t.title}{agent}{deps}")
        lines.append("")
    if not board.tasks:
        lines.append("_No tasks yet._")
    return "\n".join(lines).rstrip() + "\n"


def _write_board(project_dir: Path, board: Board) -> None:
    path = safe_join(project_dir, BOARD_RELPATH)
    if path.parent.is_dir():
        atomic_write_text(path, render_board(board))


def _session(args: argparse.Namespace) -> str | None:
    return args.session or default_session()


# --- komutlar ---------------------------------------------------------------

def cmd_task(args: argparse.Namespace) -> int:
    try:
        return _dispatch(args)
    except GateError as exc:
        _emit(args, {"completed": False, "gates": [r.to_dict() for r in exc.results]},
              "\n".join([f"Cannot complete {args.task_id}:"] +
                        [f"  [{r.status.upper():4}] {r.gate}: {r.detail}" for r in exc.results]))
        return EXIT_GATE
    except AttemptLimitError as exc:
        print(f"agentnexus: {exc}")
        return EXIT_LIMIT
    except ConflictError as exc:
        print(f"agentnexus: conflict: {exc}")
        return EXIT_CONFLICT
    except VerifyError as exc:
        print(f"agentnexus: verify: {exc}")
        return EXIT_ERROR


def resolve_project_dir(explicit: Path | None) -> Path:
    """`--project-dir` verilmemişse: geçerli dizinin üstündeki en yakın AgentNexus projesi.

    Alt dizinden çalıştırılan komut yanlışlıkla "görev yok" demesin; hook'lar da
    kökü aynı şekilde bulur.
    """
    if explicit is not None:
        return Path(explicit)
    from agentnexus.detect import find_project_root
    return find_project_root(Path.cwd()) or Path.cwd()


def _guards_observed(project_dir: Path, task: Task) -> bool:
    """Görevin güncel turu başladığından beri, görevin oturumunda koruyucu hook çalıştı mı?"""
    from agentnexus.cli_runtime import guards_observed
    start = next((h for h in reversed(task.history) if h.get("to") == "running" and h.get("from") == "pending"),
                 None)
    # Tamamlanmış görevde oturum alanı temizlenir; o turu başlatan oturuma bakılır.
    session = task.session or (start or {}).get("session")
    return guards_observed(Path(project_dir), session, (start or {}).get("at"))


def _fingerprint(project_dir: Path, task: Task) -> str | None:
    from agentnexus.cli_flow import fingerprint
    return fingerprint(Path(project_dir), task)


def _changed(project_dir: Path, task: Task) -> list[dict] | None:
    from agentnexus.cli_flow import changed
    return changed(Path(project_dir), task)


def _scope_root(project_dir: Path, task: Task) -> Path:
    from agentnexus.cli_flow import work_dir
    return work_dir(Path(project_dir), task)


def _dispatch(args: argparse.Namespace) -> int:
    args.project_dir = resolve_project_dir(args.project_dir)
    store = TaskStore(args.project_dir)
    cmd = args.task_command
    session = _session(args)
    now = now_utc()

    if cmd in ("list", "show", "next", "graph", "gates") or (cmd == "recover" and not args.apply):
        board = store.load()
        return _read_only(cmd, args, board, store, session, now)

    if cmd == "verify":
        return _verify(args, store, session)
    if cmd in ("begin", "finish", "sync", "start", "complete"):
        from agentnexus import cli_flow
        if cmd == "begin":
            return cli_flow.begin(args, store, session)
        if cmd == "sync":
            return cli_flow.sync(args, store)
        if cmd == "start":
            return _start(args, store, session)
        return cli_flow.finish(args, store, session, run_tests=(cmd == "finish"))
    if cmd == "packet":
        from agentnexus.cli_runtime import write_review_packet
        task = store.load().get(args.task_id)
        path = write_review_packet(args.project_dir, task)
        _emit(args, {"task": task.id, "packet": str(path)},
              f"{task.id}: review packet written to {path} (give this path to the reviewer)")
        return EXIT_OK
    if cmd == "approve":
        return _approve(args, store)
    if cmd == "verify-approval":
        # Onay doğrulaması ayrı işlemde: kapı reddetse bile doğrulama sonucu kalıcı olur.
        verified = _verify_approvals(args, store, save=True)
        if True:
            task = store.load().get(args.task_id)
            rows = [e for e in task.evidence if e.get("kind") == "review" and e.get("reviewer") == "orchestrator"]
            reviews = [e for e in task.evidence if e.get("kind") == "review" and e.get("reviewer") in ("reviewer", "security")]
            _emit(args, {"verified_now": verified, "approvals": rows, "reviews": reviews},
                  "\n".join([f"{args.task_id}: {verified} review/approval record(s) verified now"] + [
                      f"  {e['id']} {e['reviewer']} {e['verdict']}: "
                      f"decision={e.get('review_agent_type') or 'UNVERIFIED'} "
                      f"source={e.get('verification_source') or '-'}"
                      for e in reviews] + [
                      f"  {e['id']} {e['verdict']}: configured={e.get('configured_model')} "
                      f"runtime={e.get('verified_runtime_model') or 'UNVERIFIED'} "
                      f"issuer={e.get('issuer_agent_type') or '-'} source={e.get('verification_source') or '-'}"
                      for e in rows] or [f"{args.task_id}: no orchestrator approvals recorded"]))
            return EXIT_OK

    settings = load_settings(args.project_dir)
    max_attempts = settings["self_healing"]["max_attempts"]
    result: dict = {}
    text = ""
    events: list[tuple[str, dict]] = []  # metrikler yalnız commit'ten sonra yazılır
    try:
        with store.transaction(f"task {cmd} {getattr(args, 'task_id', '') or ''}".strip()) as board:
            text = _mutate(cmd, args, board, settings, max_attempts, session, now, result, events)
            _write_board(args.project_dir, board)
    except AttemptLimitError:
        # Başarısız durum commit edildi; panoyu ve metriği de güncelle.
        board = store.load()
        _write_board(args.project_dir, board)
        task = board.get(args.task_id)
        metrics.record(args.project_dir, "task_failed", task=task.id, agent=task.agent, session=session)
        raise
    for name, fields in events:
        metrics.record(args.project_dir, name, **fields)
    _emit(args, result, text)
    return EXIT_OK


def _start(args: argparse.Namespace, store: TaskStore, session) -> int:
    """`task start ID`: tek görev başlatır (çalışma alanını da hazırlar). Çıktı biçimi v0.2.x ile aynıdır."""
    from agentnexus import cli_flow
    settings = load_settings(args.project_dir)
    info = cli_flow._begin_one(Path(args.project_dir), store, args.task_id, session, settings, 1200.0)
    task = store.load().get(args.task_id)
    text = f"{'Started' if info['started'] else 'Already running in this session'}: {task.id}"
    ws = info.get("workspace") or {}
    if ws.get("mode") == "worktree":
        text += f"\n  workspace: {ws['path']}\n  packet: {info['packet']}"
    _emit(args, {"started": info["started"], "task": _summary(task), "workspace": info.get("workspace"),
                 "packet": info.get("packet")}, text)
    return EXIT_OK


def _mutate(cmd, args, board: Board, settings, max_attempts, session, now, out: dict, events: list) -> str:
    text = ""
    result: dict = {}
    if True:
        if cmd == "add":
            task, created = board.add(
                args.title, now=now, agent=args.agent, priority=args.priority,
                description=args.description, depends_on=args.depends, files=args.files,
                key=args.key, significant=args.significant, requires_tests=args.requires_tests,
                kind=args.kind or ("fix" if (args.agent or "").removeprefix("nexus-") == "debugger" else "change"),
                fixes=args.fixes,
            )
            result = {"created": created, "task": _summary(task)}
            text = (f"Added: {task.id} {task.title}" if created
                    else f"Exists (same key; its fields were NOT updated): {task.id} {task.title}")
        elif cmd == "move":
            task = board.transition(args.task_id, args.state, note=args.note, session=session, now=now,
                                    force=args.force)
            result = {"task": _summary(task)}
            text = f"{task.id} -> {task.state}"
        elif cmd == "heartbeat":
            task = board.heartbeat(args.task_id, session=session, now=now)
            result = {"task": _summary(task)}
            text = f"{task.id} heartbeat {task.heartbeat_at}"
        elif cmd == "depends":
            if not args.depends_on and not args.clear:
                # Argümansız çağrı eskiden bağımlılıkları sessizce siliyordu (işin sırasını değiştirir).
                raise TaskError("give the task ids this task depends on, or --clear to remove all dependencies")
            if args.depends_on and args.clear:
                raise TaskError("--clear cannot be combined with task ids")
            task = board.set_depends(args.task_id, args.depends_on, now)
            result = {"task": _summary(task)}
            text = f"{task.id} depends on: {', '.join(task.depends_on) or 'nothing'}"
        elif cmd == "review":
            orch_model = None
            if args.reviewer.removeprefix("nexus-") == "orchestrator":
                from agentnexus.cli_runtime import claude_home
                orch_model = metrics.configured_models(args.project_dir, claude_home()).get("orchestrator")
            task = board.record_review(args.task_id, reviewer=args.reviewer, verdict=args.verdict,
                                       summary=args.summary, now=now, orchestrator_model=orch_model,
                                       session=session,
                                       fingerprint=_fingerprint(args.project_dir, board.get(args.task_id)))
            result = {"task": _summary(task), "evidence": task.evidence[-1]}
            text = f"{task.id}: review {args.verdict} by {task.evidence[-1]['reviewer']} ({task.evidence[-1]['id']})"
        elif cmd == "scope":
            task = board.add_scope(args.task_id, args.add, now, session=session)
            result = {"task": _summary(task)}
            text = f"{task.id} scope: {', '.join(task.files)}"
        elif cmd == "finding":
            finding = board.add_finding(args.task_id, severity=args.severity, summary=args.summary,
                                        agent=args.agent, now=now)
            result = {"finding": finding}
            text = f"{args.task_id}: finding {finding['id']} ({finding['severity']}) recorded"
        elif cmd == "resolve":
            finding = board.resolve_finding(args.task_id, args.finding_id, note=args.note, now=now, by=args.by)
            result = {"finding": finding}
            text = f"{args.task_id}: finding {finding['id']} resolved" + (
                f" by {args.by} ({(finding.get('resolved_by') or {}).get('test') or 'no test evidence'})"
                if args.by else "")
        elif cmd == "attempt":
            task = board.attempt(args.task_id, agent=args.agent, note=args.note,
                                 max_attempts=max_attempts, session=session, now=now)
            result = {"task": _summary(task), "attempt": task.attempts[-1], "max_attempts": max_attempts}
            text = f"{task.id}: correction attempt {len(task.attempts)}/{max_attempts} recorded"
        elif cmd == "waive":
            entry = board.record_note(args.task_id, "waiver", {"waives": "reproduction",
                                                               "reason": args.reason.strip()[:1000],
                                                               "session": session}, now)
            result = {"waiver": entry}
            text = f"{args.task_id}: reproduction requirement waived ({entry['id']}): {entry['reason']}"
        elif cmd == "fail":
            task = board.fail(args.task_id, reason=args.reason, session=session, now=now)
            result = {"task": _summary(task)}
            text = f"{task.id} -> failed"
            events.append(("task_failed", {"task": task.id, "agent": task.agent, "session": session}))
        elif cmd == "reopen":
            try:
                task = board.reopen(args.task_id, reason=args.reason, session=session, now=now,
                                    max_attempts=max_attempts)
            except AttemptBudgetError:
                # Bütçesi tükenmiş görev: yalnız kullanıcı, kendi terminalinde.
                if not _is_interactive():
                    raise
                answer = input(f"{args.task_id} used its whole correction budget. Type the task id to reopen it "
                               "with a fresh budget, anything else cancels: ")
                if answer.strip() != args.task_id:
                    raise TaskError("cancelled; nothing changed") from None
                task = board.reopen(args.task_id, reason=args.reason, session=session, now=now,
                                    max_attempts=max_attempts, user_confirmed=True)
            result = {"task": _summary(task)}
            text = f"{task.id} reopened -> pending"
        elif cmd == "recover":
            stale = _stale(args, settings)
            ids = args.ids if args.ids is not None else [
                t.id for t in board.interrupted(session, now, stale)
            ]
            if session is None:
                # Oturumu bilinmeyen çağrı hiçbir görevin "kendi" görevi olduğunu
                # gösteremez: nabzı taze her aktif görev canlı sayılır.
                fresh = {t.id for t in board.active()} - {t.id for t in board.interrupted(None, now, stale)}
            else:
                fresh = {t.id for t in board.active_elsewhere(session, now, stale)}
            live = fresh & set(ids)
            if live and not args.force:
                raise TaskError(
                    f"{', '.join(sorted(live))} active in another session with a fresh heartbeat; "
                    "confirm that session has stopped, then use --force")
            tasks = board.recover(ids, session=session, now=now)
            result = {"recovered": [_summary(t) for t in tasks]}
            text = (f"Recovered {len(tasks)} task(s): " + ", ".join(t.id for t in tasks)) if tasks \
                else "No interrupted tasks."
        else:  # pragma: no cover - argparse sınırlar
            raise TaskError(f"unknown task command {cmd!r}")
    out.update(result)
    return text


def _stale(args: argparse.Namespace, settings: dict) -> timedelta:
    minutes = args.stale_minutes if args.stale_minutes is not None else settings["recovery"]["stale_after_minutes"]
    if minutes < 1:
        raise TaskError("--stale-minutes must be at least 1")
    return timedelta(minutes=minutes)


def _read_only(cmd, args, board: Board, store: TaskStore, session, now) -> int:
    if cmd == "list":
        tasks = [t for t in board.tasks.values() if not args.state or t.state in args.state]
        _emit(args, {"tasks": [_summary(t) for t in tasks]},
              "\n".join(_line(t) for t in tasks) or "No tasks.")
    elif cmd == "show":
        t = board.get(args.task_id)
        if args.json:
            print(json_text(t.to_dict()))
        else:
            print(_line(t).strip())
            if t.description:
                print(f"  description: {t.description}")
            print(f"  files: {', '.join(t.files) or '(whole project)' if t.writes else '(read-only role)'}")
            print(f"  session: {t.session or '-'}  heartbeat: {t.heartbeat_at or '-'}")
            print(f"  attempts: {len(t.attempts)}")
            if t.workspace:
                ws = t.workspace
                print("  workspace: " + (f"{ws.get('path')} ({ws.get('branch')})" if ws.get("mode") == "worktree"
                                         else f"shared project directory ({ws.get('reason')})")
                      + (f"  integrated: {str(ws['integrated'])[:10]}" if ws.get("integrated") else ""))
            claim = board.current_claim(t)
            if claim:
                print(f"  claimed by: {claim.get('agent_type') or 'agent'} {str(claim.get('agent_id'))[:12]}")
            for e in t.evidence:
                if e["kind"] == "test":
                    print(f"  {e['id']} test exit={e['exit_code']} {e['duration_s']}s `{shlex.join(e['command'])}`"
                          + (f" failing: {', '.join(e['failing'][:5])}" if e.get("failing") else ""))
                elif e["kind"] == "review":
                    print(f"  {e['id']} review {e['verdict']} by {e['reviewer']}")
                else:
                    from agentnexus.cli_flow import _evidence_line
                    print(f"  {_evidence_line(e)}")
            for f in t.findings:
                by = f" (by {f['resolved_by']['task']})" if isinstance(f.get("resolved_by"), dict) else ""
                print(f"  {f['id']} [{f['severity']}] {f['status']}{by}: {f['summary']}")
            if t.fixes:
                print(f"  corrects: {', '.join(t.fixes)}")
            for h in t.history[-8:]:
                print(f"  {h['at']} {h['from']} -> {h['to']} {h['note']}")
    elif cmd == "next":
        tasks = board.parallel_batch(args.limit) if args.parallel else board.ready()[: args.limit]
        label = "Conflict-free parallel batch" if args.parallel else "Ready"
        _emit(args, {"parallel": args.parallel, "tasks": [_summary(t) for t in tasks]},
              (f"{label}:\n" + "\n".join(_line(t) for t in tasks)) if tasks else "No ready tasks.")
    elif cmd == "graph":
        order = board.topological_order()
        # Dalgalar: bağımlılık derinliğine göre gruplanmış görevler.
        depth: dict[str, int] = {}
        for t in order:
            depth[t.id] = 1 + max((depth[d] for d in t.depends_on), default=-1)
        waves: dict[int, list[str]] = {}
        for t in order:
            waves.setdefault(depth[t.id], []).append(t.id)
        data = {"order": [t.id for t in order], "waves": [waves[k] for k in sorted(waves)]}
        text = "\n".join(f"  wave {k + 1}: {', '.join(v)}" for k, v in sorted(waves.items())) or "No tasks."
        _emit(args, data, text)
    elif cmd == "gates":
        t = board.get(args.task_id)
        _verify_in_memory(args, t)  # salt-okunur komut: doğrulama yalnız bellekte
        results = gates.evaluate(t, load_settings(args.project_dir), _fingerprint(args.project_dir, t),
                                 _guards_observed(args.project_dir, t), _changed(args.project_dir, t),
                                 scope_root=_scope_root(args.project_dir, t))
        _emit(args, {"passed": gates.passed(results), "gates": [r.to_dict() for r in results]},
              "\n".join(f"  [{r.status.upper():4}] {r.gate}: {r.detail}" for r in results))
        return EXIT_OK if gates.passed(results) else EXIT_GATE
    elif cmd == "recover":
        stale = _stale(args, load_settings(args.project_dir))
        found = board.interrupted(session, now, stale)
        elsewhere = board.active_elsewhere(session, now, stale)
        current = [t for t in board.active() if t not in found and t not in elsewhere] if args.all_active else []
        data = {
            "session": session,
            "interrupted": [_summary(t) | {"session": t.session, "heartbeat_at": t.heartbeat_at} for t in found],
            "active_elsewhere": [_summary(t) | {"session": t.session, "heartbeat_at": t.heartbeat_at}
                                 for t in elsewhere],
            "active_current_session": [_summary(t) for t in current],
        }
        lines = ["Interrupted tasks (stale heartbeat; report only, use --apply to return them to pending):"]
        lines += [_line(t) + f"  session={t.session} heartbeat={t.heartbeat_at}" for t in found] or ["  none"]
        if elsewhere:
            lines.append("Active in another live session (not interrupted; do not take over without --force):")
            lines += [_line(t) + f"  session={t.session} heartbeat={t.heartbeat_at}" for t in elsewhere]
        if args.all_active:
            lines.append("Active in this session:")
            lines += [_line(t) for t in current] or ["  none"]
        _emit(args, data, "\n".join(lines))
    return EXIT_OK


def _verify(args: argparse.Namespace, store: TaskStore, session) -> int:
    settings = load_settings(args.project_dir)
    configured = list(settings["quality_gates"].get("test_command") or [])
    command = list(args.cmd) or configured
    if configured and command != configured:
        # Yapılandırılmış test komutu varken başka komut çalıştırılmaz: hem kapı onu
        # kabul etmezdi hem de `verify`, keyfî komut çalıştırma yolu olmamalı.
        raise TaskError("this project pins its test command (quality_gates.test_command: "
                        f"{shlex.join(configured)}); 'task verify' runs only that command")
    if not command:
        raise VerifyError("no verification command given (use: task verify ID -- <command>)")
    from agentnexus.cli_flow import run_task_tests
    task, entry = run_task_tests(Path(args.project_dir), store, args.task_id, session, command, args.timeout,
                                 settings)
    passed = entry["exit_code"] == 0
    data = {"passed": passed, "task": _summary(task), "evidence": entry}
    text = (f"{task.id}: {'PASSED' if passed else 'FAILED'} (exit {entry['exit_code']}, "
            f"{entry['duration_s']}s, {entry['id']})")
    if entry["failing"]:
        text += "\n  failing: " + ", ".join(entry["failing"][:10])
    if task.state == FAILED:
        text += "\n  correction limit reached: task marked failed. Stop and report the unresolved failure."
    _emit(args, data, text)
    if task.state == FAILED:
        return EXIT_LIMIT
    return EXIT_OK if passed else EXIT_TESTS_FAILED


# --- onay doğrulama ve kullanıcı onayı ----------------------------------------

def _projects_dir() -> Path:
    from agentnexus.cli_runtime import claude_home
    return claude_home() / "projects"


def _verify_in_memory(args: argparse.Namespace, task: Task) -> int:
    from agentnexus.approvals import verify_task_approvals
    try:
        return verify_task_approvals(task, Path(args.project_dir), _projects_dir(), now_utc())
    except OSError:
        return 0


def _verify_approvals(args: argparse.Namespace, store: TaskStore, save: bool) -> int:
    """Bekleyen bağımsız kararları ve orkestratör onaylarını transcript'ten doğrular."""
    return _verify_approvals_for(Path(args.project_dir), store, args.task_id)


def _verify_approvals_for(project_dir: Path, store: TaskStore, task_id: str) -> int:
    try:
        pending = any(e.get("kind") == "review" and e.get("reviewer") != "user" and e.get("session")
                      and (not e.get("issuer_tool_use_id") or (e.get("reviewer") in ("reviewer", "security")
                           and not e.get("review_report_id"))) for e in store.load().get(task_id).evidence)
    except TaskError:
        return 0
    if not pending:
        return 0
    with store.transaction(f"task verify-approval {task_id}") as board:
        count = _verify_in_memory(argparse.Namespace(project_dir=project_dir), board.get(task_id))
    return count


def _launched_from_claude_code() -> bool:
    """Üst süreç zincirinde Claude Code var mı? (POSIX; başarısız olursa False)

    Ortam değişkenleri silinip sözde-terminal açılarak `isatty` denetimi
    aşılabilir; süreç soy ağacı bunu zorlaştırır. Mutlak değildir: zincirden
    kopan (yeniden ebeveynlenen) bir süreç bunu da aşar — bkz. SECURITY.md.
    """
    if os.name != "posix":
        return False
    pid = os.getpid()
    try:
        for _ in range(32):
            out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=5, check=False).stdout.strip()
            if not out:
                return False
            ppid_text, _, comm = out.partition(" ")
            name = Path(comm.strip()).name.lower()
            if pid != os.getpid() and (name == "claude" or name.startswith("claude-") or "claude code" in name):
                return True
            pid = int(ppid_text)
            if pid <= 1:
                return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return False


def _is_interactive() -> bool:
    """Gerçek bir kullanıcı terminali mi? Claude Code'un araç alt süreçleri değildir."""
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return False
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
    except (AttributeError, ValueError):
        return False
    return not _launched_from_claude_code()


def _state_digest(task: Task) -> str:
    """Onay ekranında gösterilen durumun özeti: kullanıcı okurken değişirse onay kaydedilmez."""
    payload = json.dumps([task.state, task.epoch, task.attempts, task.evidence, task.findings], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _approve(args: argparse.Namespace, store: TaskStore) -> int:  # noqa: C901
    """Kullanıcının kendi onayı. Bir ajanın kullanıcı adına onay vermesini önlemek
    için yalnız etkileşimli terminalde ve görev kimliği elle yazılarak kabul edilir."""
    if not _is_interactive():
        print("agentnexus: 'task approve' records YOUR approval and must be run by you in your own terminal "
              "(not from inside a Claude Code session, a script or a pipe).", file=sys.stderr)
        return EXIT_ERROR
    task = store.load().get(args.task_id)
    settings = load_settings(args.project_dir)
    print(f"{task.id} [{task.priority}] {task.title}  (state: {task.state}, agent: {task.agent or '-'})")
    for e in task.evidence:
        if e["kind"] == "test":
            print(f"  {e['id']} test exit={e['exit_code']} `{shlex.join(e['command'])}`")
        elif e["kind"] == "review":
            runtime = f" runtime={e.get('verified_runtime_model') or 'UNVERIFIED'}" if e["reviewer"] == "orchestrator" else ""
            print(f"  {e['id']} review {e['verdict']} by {e['reviewer']}{runtime}")
        else:
            from agentnexus.cli_flow import _evidence_line
            print(f"  {_evidence_line(e)}")
    for f in task.findings:
        print(f"  {f['id']} [{f['severity']}] {f['status']}: {f['summary']}")
    for r in gates.evaluate(task, settings, _fingerprint(args.project_dir, task),
                            _guards_observed(args.project_dir, task), _changed(args.project_dir, task),
                            scope_root=_scope_root(args.project_dir, task)):
        print(f"  [{r.status.upper():4}] {r.gate}: {r.detail}")
    shown = _state_digest(task)
    answer = input(f"Type the task id ({task.id}) to record '{args.verdict}', anything else cancels: ")
    if answer.strip() != task.id:
        print("Cancelled; nothing recorded.")
        return EXIT_ERROR
    # Bilgi faktörü: onay parolası ayarlıysa (ya da proje zorunlu kılıyorsa) parola istenir.
    from agentnexus import userauth
    source = "interactive-tty"
    if userauth.is_configured():
        import getpass
        if not userauth.verify(getpass.getpass("Approval passphrase: ")):
            print("agentnexus: wrong approval passphrase; nothing recorded.", file=sys.stderr)
            return EXIT_ERROR
        source = "passphrase"
    elif settings["quality_gates"]["require_approval_passphrase"]:
        print("agentnexus: this project requires an approval passphrase and none is set. Run 'agentnexus "
              "approval set-passphrase' first.", file=sys.stderr)
        return EXIT_ERROR
    else:
        print("note: no approval passphrase is set; this approval only shows that someone was at a terminal "
              "outside Claude Code. Set one with 'agentnexus approval set-passphrase'.")
    with store.transaction(f"task approve {args.task_id}") as board:
        current = board.get(args.task_id)
        if _state_digest(current) != shown:
            # Siz ekranı okurken bir ajan görevi değiştirdi: gördüğünüz durumu onaylamış olmazsınız.
            raise TaskError(f"{task.id} changed while you were reviewing it; nothing recorded. Run "
                            "'agentnexus task approve' again to see the current state")
        board.record_review(args.task_id, reviewer="user", verdict=args.verdict, summary=args.summary,
                            now=now_utc(), user_confirmed=True, user_source=source,
                            fingerprint=_fingerprint(args.project_dir, current))
        _write_board(args.project_dir, board)
    print(f"{task.id}: your verdict '{args.verdict}' was recorded.")
    return EXIT_OK
