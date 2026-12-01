"""Bileşik akış komutları: `task begin`, `task finish`, `task sync`, `brief`, `integrate`, `workspace`.

Amaç iki yönlü:

* **Doğruluk** — görev başına çalışma alanı, commit'e bağlı kanıt, gerçek fark
  üzerinde kapsam denetimi, bütünleştirme ve bütünleştirme sonrası doğrulama tek
  ve deterministik bir yoldan geçer.
* **Maliyet** — orkestratörün her model turu bağlamın tamamını yeniden okutur.
  Bir görevi başlatmak ya da bitirmek için gereken adımlar tek komutta toplanır
  ve çıktı kısa tutulur.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from agentnexus import gates, metrics, state, workspace
from agentnexus.fsutil import atomic_write_text, file_lock, safe_join
from agentnexus.memory import MEMORY_DIRNAME
from agentnexus.settings import load_settings
from agentnexus.tasks import (
    ACTIVE,
    COMPLETED,
    FAILED,
    PENDING,
    AttemptLimitError,
    ConflictError,
    GateError,
    Task,
    TaskError,
    TaskStore,
    now_utc,
)
from agentnexus.verify import VerifyError, run_verification
from agentnexus.workspace import IntegrationConflict, WorkspaceError

EXIT_OK, EXIT_ERROR, EXIT_GATE, EXIT_LIMIT, EXIT_TESTS_FAILED, EXIT_CONFLICT, EXIT_INTEGRATION = 0, 1, 3, 4, 5, 6, 7
PACKET_DIR_RELPATH = f"{MEMORY_DIRNAME}/packets"
GIT_LOCK_TIMEOUT = 900.0


# --- çalışma alanı yardımcıları ------------------------------------------------

def ws_of(task: Task) -> dict | None:
    ws = task.workspace
    return ws if isinstance(ws, dict) and ws.get("mode") == "worktree" else None


def work_dir(project: Path, task: Task) -> Path:
    """Görevin dosyalarının bulunduğu dizin: worktree varsa o, yoksa proje."""
    ws = ws_of(task)
    if ws and ws.get("path") and Path(ws["path"]).is_dir() and not ws.get("removed"):
        return Path(ws["path"])
    return Path(project)


@contextmanager
def git_lock(project: Path) -> Iterator[None]:
    """Bütünleştirme dalına dokunan işlemler tek tek yapılır (süreçler arası kilit)."""
    directory = state.ensure_state_dir(project)
    with file_lock(directory / "git.lock", GIT_LOCK_TIMEOUT):
        yield


def fingerprint(project: Path, task: Task) -> str | None:
    """Kanıtın bağlandığı içerik özeti.

    Worktree'de: görev dalının commit'inin ağaç kimliği (tüm dosyalar, boyut
    sınırı yok). Commit'lenmemiş değişiklik varsa her seferinde farklı bir değer
    döner; böylece o hâlde alınmış bir kanıt hiçbir commit'le eşleşmez.
    Ortak ağaçta: bildirilen kapsamın içerik özeti (v0.2.1 davranışı).
    """
    ws = ws_of(task)
    if ws:
        path = Path(ws.get("path", ""))
        if ws.get("removed") or not path.is_dir():
            return ws.get("tree")
        try:
            dirty = workspace.dirty_paths(path, None, load_settings(project))
            if not dirty:
                return workspace.tree_of(path, "HEAD")
            return "uncommitted:" + hashlib.sha256(
                ("\n".join(dirty) + now_utc().isoformat()).encode()).hexdigest()[:16]
        except WorkspaceError:
            return None
    from agentnexus.fingerprint import scope_fingerprint
    try:
        return scope_fingerprint(Path(project), task.write_scopes())
    except (TaskError, OSError):
        return None


def changed(project: Path, task: Task) -> list[dict] | None:
    """Görev dalının bütünleştirme dalından ayrıldığından beri değiştirdiği yollar (worktree yoksa None)."""
    ws = ws_of(task)
    if not ws:
        return None
    if ws.get("changed") is not None and (ws.get("removed") or ws.get("integrated")):
        return list(ws["changed"])
    try:
        return workspace.changed_entries(state.canonical_root(project), workspace.INTEGRATION_BRANCH,
                                         workspace.task_branch(task.id))
    except WorkspaceError:
        return None


def resolve_mode(project: Path, task: Task, settings: dict) -> tuple[str, str]:
    """(kip, neden): "worktree" | "shared" | "none"."""
    if not task.writes:
        return "none", "read-only role"
    scopes = task.write_scopes()
    if scopes == [f"{MEMORY_DIRNAME}/memory"]:
        return "shared", "writes project memory notes only"
    wanted = settings["workspace"]["mode"]
    if wanted == "shared":
        return "shared", "workspace.mode is 'shared'"
    root = state.canonical_root(project)
    reason = workspace.unsupported_reason(root)
    if reason is None and not Path(workspace.task_path(root, task.id)).is_dir():
        reason = workspace.worktree_write_blocked(root)   # ör. sandbox'lı oturum: worktree oluşturulamaz
    if reason is None:
        dirty = workspace.dirty_paths(root, scopes, settings)
        if dirty:
            shown = ", ".join(dirty[:5]) + (" …" if len(dirty) > 5 else "")
            reason = f"uncommitted changes in the task's files ({shown})"
    if reason is None:
        return "worktree", ""
    if wanted == "worktree":
        raise TaskError(f"workspace.mode is 'worktree' but {reason}")
    return "shared", reason


# --- paketler --------------------------------------------------------------------

def _evidence_line(e: dict) -> str:
    kind = e.get("kind")
    if kind in ("test", "baseline"):
        failing = f"; failing: {', '.join(e['failing'][:8])}" if e.get("failing") else ""
        return (f"{e['id']} {kind} exit {e.get('exit_code')} `{shlex.join(e.get('command', []))}`"
                f"{failing}")
    if kind == "review":
        return f"{e['id']} review {e.get('verdict')} by {e.get('reviewer')}: {e.get('summary', '')[:300]}"
    if kind == "integration":
        return f"{e['id']} integrated as {str(e.get('commit'))[:10]}"
    if kind == "waiver":
        return f"{e['id']} waiver ({e.get('waives')}): {e.get('reason', '')[:200]}"
    return f"{e.get('id')} {kind}"


def write_task_packet(project: Path, task: Task, settings: dict) -> Path:
    """Uzman ajanın tek okumada işe başlayabilmesi için görev paketi.

    Orkestratör bu bilgileri kendi çıktısında yeniden yazmaz; ajana yalnız paketin
    yolunu verir.
    """
    root = state.canonical_root(project)
    ws = ws_of(task)
    cmd = settings["quality_gates"].get("test_command")
    lines = [f"# Task {task.id} — {task.title}", "",
             f"- Role: nexus-{task.agent or 'developer'} · Priority: {task.priority} · Kind: {task.kind} · "
             f"Round: {task.epoch}"]
    if task.depends_on:
        lines.append(f"- Depends on (already completed): {', '.join(task.depends_on)}")
    lines += ["", "## What to do", "", task.description.strip() or task.title, ""]
    lines += ["## Files you may change", ""]
    if not task.writes:
        lines.append("- none (read-only role)")
    else:
        lines += [f"- `{f}`" for f in task.files] or (
            ["- project memory notes only (`.agentnexus/memory/*.md`)"]
            if task.write_scopes() == [f"{MEMORY_DIRNAME}/memory"] else ["- the whole project (no files declared)"])
        lines.append("")
        lines.append("Changes outside these paths fail the scope check. If you need another file, stop and say "
                     "which one.")
    lines += ["", "## Where to work", ""]
    if ws:
        lines += [f"Work ONLY in this directory — an isolated git checkout for this task (branch `{ws['branch']}`):",
                  "", f"    {ws['path']}", "",
                  "- Read, Write, Edit, Grep, Glob: use paths under that directory.",
                  "- Bash: your commands run there when AgentNexus guard hooks are active; otherwise start each "
                  f"command with `cd {shlex.quote(ws['path'])} &&`.",
                  "- Do not edit the same files in the main project directory, and do not switch branches.",
                  "- You do not need to commit; AgentNexus commits your work when it is verified."]
    else:
        reason = (task.workspace or {}).get("reason")
        lines.append(f"Work in the project directory: `{root}`"
                     + (f" (no isolated workspace: {reason})." if reason else "."))
    lines += ["", "## Tests", ""]
    if cmd:
        lines.append(f"Test command (pinned): `{shlex.join(cmd)}`. Run it through AgentNexus so the result is "
                     f"recorded: `agentnexus task verify {task.id}`.")
    else:
        lines.append(f"No test command is pinned. Run the project's tests with `agentnexus task verify {task.id} "
                     "-- <command>` so the result is recorded.")
    if task.kind == "fix":
        reds = [e for e in task.evidence if e.get("kind") in ("test", "baseline") and e.get("exit_code") not in (0, None)]
        lines.append("")
        if reds:
            lines.append(f"This is a bug fix and a failing run is already recorded ({reds[-1]['id']}"
                         + (f"; failing: {', '.join(reds[-1]['failing'][:8])}" if reds[-1].get("failing") else "")
                         + "). Fix the cause; do not weaken or delete tests.")
        else:
            lines.append("This is a bug fix and the existing tests pass. FIRST add a test that fails because of "
                         f"the bug and run `agentnexus task verify {task.id}` (it must fail once), THEN fix the "
                         "code and verify again. A fix without a recorded failing run cannot be completed.")
    notes = [f"- attempt {a['n']}: {a.get('note', '')}" for a in task.attempts]
    notes += [f"- {f['id']} [{f['severity']}] {f['summary']}" for f in task.findings if f.get("status") == "open"]
    last_fail = next((e for e in reversed(task.evidence)
                      if e.get("kind") == "test" and e.get("exit_code") not in (0, None)), None)
    if notes or last_fail:
        lines += ["", "## Earlier attempts and open findings", ""] + notes
        if last_fail and last_fail.get("tail"):
            lines += ["", f"Last failing run ({last_fail['id']}):", "", "```", last_fail["tail"][-2500:], "```"]
    try:
        from agentnexus import learning
        learned = learning.packet_lines(project, task, settings)
    except Exception:   # öğrenme katmanı en iyi çabadır: görev paketini asla engellemez
        if learning.strict():
            raise
        learned = []
    if learned:
        lines += [""] + learned
    lines += ["", "## When you are done", "",
              "Reply in at most 8 lines: files changed, what you verified (verify id), anything you could not do. "
              "Do not paste code or diffs."]
    target = safe_join(root, f"{PACKET_DIR_RELPATH}/{task.id}.md")
    atomic_write_text(target, "\n".join(lines) + "\n")
    return target


def append_memory(project: Path, note_file: str, text: str) -> bool:
    """Bellek notuna tarihli giriş ekler (kilitli, atomik). Bellek dizini yoksa hiçbir şey yazmaz."""
    from datetime import datetime, timezone
    target = safe_join(state.canonical_root(project), f"{MEMORY_DIRNAME}/memory/{note_file}")
    if not target.parent.is_dir():
        return False
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with file_lock(target.parent.parent / "memory.lock"):
        existing = target.read_text(encoding="utf-8") if target.is_file() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        atomic_write_text(target, f"{existing}\n## {stamp}\n\n{text[:20000]}\n")
    return True


def append_line(project: Path, note_file: str, line: str) -> bool:
    """Bellek notuna tek satır ekler (kilitli, atomik); başlık eklemez."""
    target = safe_join(state.canonical_root(project), f"{MEMORY_DIRNAME}/memory/{note_file}")
    if not target.parent.is_dir():
        return False
    with file_lock(target.parent.parent / "memory.lock"):
        existing = target.read_text(encoding="utf-8") if target.is_file() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        atomic_write_text(target, existing + line.rstrip("\n") + "\n")
    return True


def record_test_result(project: Path, task: Task, entry: dict, label: str | None = None) -> None:
    """Her test koşusunu `test-results.md`ye yazar — ajanın hatırlamasına bırakılmaz.

    Yalnız komut, sonuç, süre ve başarısız test adları yazılır; test ÇIKTISI yazılmaz
    (çıktı gizli bilgi içerebilir ve bellek notları kullanıcı tarafından commit'lenebilir).
    """
    from datetime import datetime, timezone
    try:
        code = entry.get("exit_code")
        failing = f" · failing: {', '.join(entry['failing'][:8])}" if entry.get("failing") else ""
        line = (f"- {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} · {task.id} · "
                f"{label or entry.get('id') or entry.get('kind', 'test')} · "
                + ("PASSED" if code == 0 else f"FAILED (exit {code})")
                + f" · {entry.get('duration_s')}s · `{shlex.join(entry.get('command', []))}`{failing}")
        append_line(project, "test-results.md", line)
    except (OSError, ValueError):
        pass  # bellek notu en iyi çabadır: test kanıtının kendisi durum kaydındadır


ARCH_START = "<!-- agentnexus:generated:start -->"
ARCH_END = "<!-- agentnexus:generated:end -->"
_ARCH_PLACEHOLDER = "_Not scanned yet. Run the `nexus-scan` skill._"


def _project_files(root: Path, limit: int = 4000) -> list[str]:
    """Projenin dosya listesi: git varsa bütünleşmiş (yoksa HEAD) ağaç, yoksa dizin taraması."""
    if workspace.available() and (root / ".git").exists():
        for ref in (workspace.INTEGRATION_BRANCH, "HEAD"):
            out = workspace.git(root, "ls-tree", "-r", "--name-only", "-z", ref, check=False)
            if out.returncode == 0 and out.stdout:
                return [p for p in out.stdout.split("\0") if p][:limit]
    import os
    files: list[str] = []
    skip = {"node_modules", "__pycache__", "venv", "target", "build", "dist", "vendor"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in skip)
        for name in sorted(filenames):
            if not name.startswith("."):
                files.append((Path(dirpath) / name).relative_to(root).as_posix())
        if len(files) >= limit:
            break
    return files[:limit]


def refresh_architecture(project: Path, settings: dict) -> bool:
    """`architecture.md` içindeki ÜRETİLEN bölümü projenin gerçek durumundan yeniden yazar.

    Mimari notun dolması bir ajanın bunu hatırlamasına bağlı değildir: her görev
    başlangıcında ve her tamamlanmada, AgentNexus'un kendi bildiği olgular (yerleşim,
    test komutu, hangi görevin hangi dosyaları değiştirdiği) yazılır. İşaretler arasındaki
    bölüm AgentNexus'undur; dışındaki metin (ajanların ya da kullanıcının yazdığı
    tasarım notları) olduğu gibi korunur. Dosya içeriği okunmaz, yalnız yollar yazılır.
    """
    from datetime import datetime, timezone

    from agentnexus.detect import detect
    root = state.canonical_root(project)
    target = safe_join(root, f"{MEMORY_DIRNAME}/memory/architecture.md")
    if not target.parent.is_dir():
        return False
    try:
        board = TaskStore(root).load()
        files = _project_files(root)
        info = detect(root)
    except (TaskError, OSError, WorkspaceError, ValueError):
        return False
    top: dict[str, list[str]] = {}
    for path in files:
        head, _, rest = path.partition("/")
        top.setdefault(head if rest else ".", []).append(rest or head)
    cmd = settings["quality_gates"].get("test_command")
    ws = workspace_summary(root, settings)
    lines = [ARCH_START,
             f"## Project facts (generated by AgentNexus, {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})",
             "",
             f"- Build / package markers: {', '.join(info.get('markers') or []) or 'none found'}",
             "- Test command: " + (f"`{shlex.join(cmd)}` (pinned)" if cmd else "not pinned"),
             "- Task workspaces: " + ("one git worktree per task" if ws["mode"] == "worktree"
                                      else f"shared project directory ({ws['reason']})"),
             f"- Files: {len(files)}" + (" (list truncated)" if len(files) >= 4000 else ""),
             "", "### Layout", ""]
    for name in sorted(top, key=lambda n: (n == ".", n)):
        entries = top[name]
        shown = ", ".join(f"`{e}`" for e in entries[:8]) + (f" … (+{len(entries) - 8})" if len(entries) > 8 else "")
        lines.append(f"- top-level files: {shown}" if name == "." else f"- `{name}/` ({len(entries)} files): {shown}")
    if not files:
        lines.append("- (no files yet)")
    done = [t for t in board.tasks.values() if t.state == COMPLETED]
    if done:
        lines += ["", "### What each completed task changed", ""]
        for t in done[-40:]:
            changed_paths = [c.get("path", "") for c in ((t.workspace or {}).get("changed") or [])] or list(t.files)
            shown = ", ".join(f"`{p}`" for p in changed_paths[:10]) + (" …" if len(changed_paths) > 10 else "")
            lines.append(f"- {t.id} ({t.agent or '-'}) {t.title}: {shown or '(no files recorded)'}")
    lines.append(ARCH_END)
    block = "\n".join(lines)
    with file_lock(target.parent.parent / "memory.lock"):
        text = target.read_text(encoding="utf-8") if target.is_file() else "# Architecture\n"
        if ARCH_START in text and ARCH_END in text:
            new = text[:text.index(ARCH_START)] + block + text[text.index(ARCH_END) + len(ARCH_END):]
        else:
            new = text.replace(_ARCH_PLACEHOLDER, "").rstrip("\n") + "\n\n" + block + "\n"
        import re
        if re.sub(r"generated by AgentNexus, [^)]*\)", "", new) == re.sub(r"generated by AgentNexus, [^)]*\)", "", text):
            return False  # içerik değişmedi: dosyaya dokunma
        atomic_write_text(target, new)
    return True


# --- begin -----------------------------------------------------------------------

def _short(project: Path, path: str) -> str:
    """Proje köküne göreli yol (ajanların çalışma dizini proje köküdür); dışarıdaysa olduğu gibi."""
    try:
        return Path(path).resolve().relative_to(state.canonical_root(project)).as_posix()
    except ValueError:
        return str(path)


def _begin_one(project: Path, store: TaskStore, task_id: str, session: str | None, settings: dict,
               timeout: float) -> dict:
    from agentnexus.cli_tasks import _write_board

    with store.transaction(f"task begin {task_id}") as board:
        task, started = board.start(task_id, session=session, now=now_utc())
        previous = dict(task.workspace or {})
        holder = board.current_claim(task)
        _write_board(project, board)
    if not started and holder is not None:
        # Görev bu oturumda zaten yürüyor VE bu turda bir ajan onu üstlenmiş: ikinci bir
        # ajana devretmek aynı işi iki kez yaptırırdı (ör. arka planda çalışan orkestratör
        # bitmeden yeniden başlatılırsa).
        raise ConflictError(
            f"{task_id} is already being worked on in this round by {holder.get('agent_type') or 'an agent'} "
            f"({str(holder.get('agent_id'))[:8]}); do not delegate it again. Wait for that agent, or — if it "
            "was interrupted — run 'agentnexus task recover --apply --ids " + task_id + " --force' first")
    info: dict = {"id": task.id, "agent": task.agent, "started": started}
    if started or not previous:
        try:
            mode, reason = resolve_mode(project, task, settings)
            if mode == "worktree":
                with git_lock(project):
                    integ = workspace.ensure_integration(project, settings)
                    ws = workspace.create_task_workspace(project, task.id, integ["tip"], settings,
                                                         fresh=bool(previous.get("integrated")))
                ws["base_branch"] = integ["base_branch"]
            elif mode == "shared":
                root = state.canonical_root(project)
                pending = workspace.pending_count(root) if workspace.unsupported_reason(root) is None else 0
                if pending:
                    raise TaskError(
                        f"{pending} integrated commit(s) are not applied to your branch yet, and this task would "
                        f"work in the shared project directory ({reason}) without them. Apply them first "
                        "('agentnexus integrate --apply'), or commit/stash the uncommitted changes so the task "
                        "can use its own workspace")
                ws = {"mode": "shared", "reason": reason}
            else:
                ws = None
        except (TaskError, WorkspaceError, state.StateError) as exc:
            with store.transaction(f"task begin {task_id} rollback") as board:
                board.transition(task_id, PENDING, note=f"workspace could not be prepared: {exc}"[:500],
                                 session=session, now=now_utc(), force=True)
                _write_board(project, board)
            raise TaskError(str(exc)) from exc
        baseline = None
        cmd = settings["quality_gates"].get("test_command")
        has_red = any(e.get("kind") in ("test", "baseline") and e.get("exit_code") not in (0, None)
                      for e in task.evidence)
        if task.kind == "fix" and cmd and not has_red and gates.tests_required(task, settings) \
                and settings["quality_gates"].get("require_reproduction_for_fixes", True):
            task.workspace = ws
            try:
                baseline = run_verification(list(cmd), work_dir(project, task), timeout)
            except VerifyError as exc:
                info["baseline_error"] = str(exc)
        with store.transaction(f"task begin {task_id} workspace") as board:
            task = board.set_workspace(task_id, ws, now_utc())
            if baseline is not None:
                entry = board.record_baseline(task_id, baseline, now_utc())
                info["baseline"] = {"id": entry["id"], "exit_code": entry["exit_code"],
                                    "failing": entry.get("failing", [])[:8]}
        if baseline is not None:
            record_test_result(project, task, entry, f"{entry['id']} baseline (before the fix)")
            try:   # aynı başarısızlık daha önce görüldüyse öğrenilen kural bu görevin paketine girer
                from agentnexus import learning
                learning.observe_test(project, task, entry, settings)
            except Exception:
                if learning.strict():
                    raise
                pass
        if started:
            metrics.record(project, "task_started", task=task.id, agent=task.agent, session=session)
    info["workspace"] = task.workspace
    info["packet"] = str(write_task_packet(project, task, settings))
    return info


def begin(args: argparse.Namespace, store: TaskStore, session: str | None) -> int:
    from agentnexus.cli_tasks import _emit

    project = Path(args.project_dir)
    settings = load_settings(project)
    ids = list(getattr(args, "task_ids", None) or [])
    if not ids:
        ids = [t.id for t in store.load().parallel_batch(getattr(args, "limit", None))]
    started, lines, worst = [], [], EXIT_OK
    for task_id in ids:
        try:
            info = _begin_one(project, store, task_id, session, settings, getattr(args, "timeout", 1200.0))
        except ConflictError as exc:
            lines.append(f"{task_id} not started (file conflict; leave it for the next batch): {exc}")
            worst = worst or EXIT_CONFLICT
            continue
        except (TaskError, WorkspaceError) as exc:
            lines.append(f"{task_id} not started: {exc}")
            worst = EXIT_ERROR
            continue
        started.append(info)
        ws = info.get("workspace") or {}
        # Kısa, proje köküne göreli yollar: orkestratörün her turda yeniden okuduğu çıktı küçük kalsın.
        where = (f"workspace {_short(project, ws['path'])}" if ws.get("mode") == "worktree"
                 else f"shared project directory ({ws.get('reason')})" if ws else "read-only role")
        line = (f"{info['id']} started -> nexus-{info['agent'] or 'developer'} | {where} | packet "
                f"{_short(project, info['packet'])}")
        if info.get("baseline"):
            b = info["baseline"]
            line += (f" | baseline {b['id']}: " +
                     ("FAILS as expected" + (f" ({', '.join(b['failing'])})" if b["failing"] else "")
                      if b["exit_code"] else "tests PASS before the fix — a failing test must be added first"))
        if info.get("baseline_error"):
            line += f" | baseline not run: {info['baseline_error']}"
        lines.append(line)
    if not ids:
        lines.append("No ready tasks.")
    try:
        refresh_architecture(project, settings)   # mimari not, ilk değişiklikten önce de dolu olsun
    except OSError:
        pass
    _emit(args, {"started": started, "messages": lines}, "\n".join(lines))
    return worst


# --- test koşusu -------------------------------------------------------------------

def run_task_tests(project: Path, store: TaskStore, task_id: str, session: str | None, command: list[str],
                   timeout: float, settings: dict) -> tuple[Task, dict]:
    """Görevin testlerini (worktree'de: önce commit ederek) koşturur ve kanıtı kaydeder."""
    from agentnexus.cli_tasks import _write_board

    with store.transaction(f"task verify {task_id} (start)") as board:
        task = board.get(task_id)
        if task.state not in ACTIVE:
            raise TaskError(f"{task.id} is {task.state}; start it before verifying")
        board._check_owner(task, session)
        board._touch(task, now_utc())  # uzun test koşusu boyunca görev "kesintiye uğramış" görünmesin
    ws = ws_of(task)
    tested: dict | None = None
    if ws and (ws.get("removed") or not ws.get("path") or not Path(ws["path"]).is_dir()):
        raise TaskError(f"{task_id}: task workspace is unavailable; restore it before verification")
    if ws:
        tested = workspace.checkpoint(Path(ws["path"]), f"{task.id}: checkpoint (round {task.epoch})", settings)
    starting_fp = tested["tree"] if tested is not None else fingerprint(project, task)
    # Ayrı yüklenen görev nesnelerinden karşılaştırılır; heartbeat gibi sıradan
    # canlılık güncellemeleri bir koşuyu geçersiz kılmaz.
    execution = (task.epoch, task.session, task.claim, task.files, task.agent, task.workspace)
    evidence = run_verification(command, work_dir(project, task), timeout)
    with store.transaction(f"task verify {task_id}") as board:
        current = board.get(task_id)
        if execution != (current.epoch, current.session, current.claim, current.files, current.agent,
                         current.workspace):
            raise TaskError(f"{task_id} changed round, owner, scope or workspace during verification; "
                            "the result was not recorded. Verify the current task again")
        if tested is not None:
            # Kanıt TEST EDİLEN commit'in ağacına bağlanır. Koşu sırasında dal ilerlediyse ya da
            # commit'lenmemiş görev içeriği oluştuysa kanıt hiçbir commit'le eşleşmez (yeniden koşulur).
            path = Path(ws["path"])
            unchanged = workspace.tree_of(path, "HEAD") == tested["tree"] \
                and not workspace.dirty_paths(path, None, settings)
            evidence["fingerprint"] = tested["tree"] if unchanged else f"changed-during-test:{now_utc().isoformat()}"
            evidence["commit"] = tested["commit"]
        else:
            ending_fp = fingerprint(project, current)
            evidence["fingerprint"] = (starting_fp if starting_fp and starting_fp == ending_fp else
                                       (f"changed-during-test:{now_utc().isoformat()}"
                                        if starting_fp and ending_fp else None))
        task = board.record_test(task_id, evidence, max_attempts=settings["self_healing"]["max_attempts"],
                                 now=now_utc(), session=session)
        entry = task.evidence[-1]
        _write_board(project, board)
    metrics.record(project, "verification", task=task.id, agent=task.agent, session=session,
                   exit_code=entry["exit_code"], duration_s=entry["duration_s"])
    record_test_result(project, task, entry)
    try:
        from agentnexus import learning
        learning.observe_test(project, task, entry, settings)
    except Exception:   # öğrenme kaydı test kanıtını ya da akışı asla etkilemez
        if learning.strict():
            raise
        pass
    return task, entry


def _reusable_pass(task: Task, settings: dict, current_fp: str | None) -> dict | None:
    """Güncel turda, şu anki içerikle aynı içerikte alınmış geçen bir koşu varsa yeniden koşturma."""
    if not current_fp:
        return None
    runs = sorted((e for e in task.evidence if e.get("kind") == "test" and e.get("epoch", 0) == task.epoch),
                  key=lambda e: e.get("started_at", e["at"]))
    if not runs:
        return None
    latest = runs[-1]
    pinned = settings["quality_gates"].get("test_command")
    if latest.get("exit_code") == 0 and latest.get("source") == "executed" \
            and latest.get("fingerprint") == current_fp \
            and (not pinned or list(latest.get("command", [])) == list(pinned)):
        return latest
    return None


# --- finish / complete -------------------------------------------------------------

def _gate_lines(results) -> list[str]:
    return [f"  [{r.status.upper():4}] {r.gate}: {r.detail}" for r in results]


def finish_one(project: Path, store: TaskStore, task_id: str, session: str | None, settings: dict, *,
               run_tests: bool, timeout: float) -> tuple[int, str, dict]:
    """Bir görevi bitirir: commit → (gerekirse) test → kapılar → bütünleştirme → tamamlama.

    Döndürür: (çıkış kodu, metin, veri). Her adım kendi kanıtını kaydeder; bir adım
    başarısız olursa sonraki adımlar çalışmaz ve görev tamamlanmış sayılmaz.
    """
    from agentnexus.cli_tasks import _guards_observed, _summary, _verify_approvals_for, _write_board

    board = store.load()
    task = board.get(task_id)
    if task.state == COMPLETED:
        return EXIT_ERROR, f"{task_id} is already completed", {"completed": False}
    if task.state in ACTIVE:
        board._check_owner(task, session)   # başka oturumun görevi: hiçbir adım (commit, test, birleştirme) atılmaz
    if task.state not in ACTIVE:
        return EXIT_ERROR, (f"{task_id} is {task.state}; only running, reviewing or testing tasks can "
                            "be finished"), {"completed": False}
    ws = ws_of(task)
    if ws and (ws.get("removed") or not ws.get("path") or not Path(ws["path"]).is_dir()):
        return EXIT_ERROR, f"{task_id}: task workspace is unavailable; restore it before completion", {
            "completed": False}
    ws_path = Path(ws["path"]) if ws and Path(ws.get("path", "")).is_dir() else None
    out: list[str] = []
    checkpoint: dict | None = None
    if ws_path is not None:
        checkpoint = workspace.checkpoint(ws_path, f"{task.id}: checkpoint (round {task.epoch})", settings)

    # 1. Testler (gerekliyse ve aynı içerikte geçen bir koşu yoksa).
    if run_tests and gates.tests_required(task, settings):
        reused = _reusable_pass(task, settings, fingerprint(project, task))
        if reused is None:
            command = list(settings["quality_gates"].get("test_command") or [])
            if not command:
                last = next((e for e in reversed(task.evidence) if e.get("kind") == "test"), None)
                command = list(last.get("command", [])) if last else []
            if not command:
                return EXIT_GATE, (f"{task_id}: no test command is pinned and none was run for this task. Pin one "
                                   "('agentnexus config test-command -- <command>', user) or have the implementing "
                                   f"agent run 'agentnexus task verify {task_id} -- <command>'"), {"completed": False}
            task, entry = run_task_tests(project, store, task_id, session, command, timeout, settings)
            if entry["exit_code"] != 0:
                text = (f"{task_id}: tests FAILED (exit {entry['exit_code']}, {entry['id']}, "
                        f"{entry['duration_s']}s)")
                if entry.get("failing"):
                    text += "\n  failing: " + ", ".join(entry["failing"][:10])
                tail = (entry.get("tail") or "").strip().splitlines()[-12:]
                if tail:
                    text += "\n  " + "\n  ".join(tail)
                if task.state == FAILED:
                    return EXIT_LIMIT, text + ("\n  correction limit reached: task marked failed. Stop and report "
                                               "the unresolved failure."), {"completed": False, "evidence": entry}
                used = len(task.attempts)
                limit = settings["self_healing"]["max_attempts"]
                return EXIT_TESTS_FAILED, text + (
                    f"\n  next: agentnexus task attempt {task_id} --agent debugger --note \"<hypothesis>\" "
                    f"({used}/{limit} used), delegate the fix, then finish again"), {"completed": False,
                                                                                    "evidence": entry}
            out.append(f"  tests: {entry['id']} passed ({entry['duration_s']}s)")
        else:
            out.append(f"  tests: {reused['id']} still valid (content unchanged)")
        task = store.load().get(task_id)

    # 2. Kapılar (bütünleştirmeden önce): onay doğrulaması, kapsam, inceleme…
    _verify_approvals_for(project, store, task_id)
    task = store.load().get(task_id)
    fp = fingerprint(project, task)
    if ws_path is not None:
        # Bütünleşecek olan, kapıların baktığı İÇERİĞİN commit'idir (dalın sonradan ilerleyen ucu değil).
        checkpoint = {"commit": workspace._rev(ws_path, "HEAD"), "tree": workspace.tree_of(ws_path, "HEAD")}
    diff = changed(project, task)
    observed = _guards_observed(project, task)
    results = gates.evaluate(task, settings, fp, observed, diff, scope_root=work_dir(project, task))
    if not gates.passed(results):
        text = "\n".join([f"Cannot complete {task_id}:"] + _gate_lines(results))
        failed = {r.gate for r in results if r.status == gates.FAIL}
        if "approval" in failed or "enforcement" in failed:
            root = state.canonical_root(project)
            text += ("\n  if the user has to approve: they run this in a terminal application outside Claude "
                     f"(not Claude's own terminal panel, not a '!' command):\n    agentnexus task approve {task_id} "
                     f"--project-dir {shlex.quote(str(root))}")
        if "review" in failed and failed <= {"review", "approval"}:
            from agentnexus.cli_runtime import write_review_packet
            packet = _short(project, str(write_review_packet(project, task)))
            text += (f"\n  next: have nexus-reviewer read {packet} and record its verdict with 'agentnexus task "
                     f"review {task_id} --reviewer nexus-reviewer --verdict …', then finish again")
        return EXIT_GATE, text, {"completed": False, "gates": [r.to_dict() for r in results]}

    # 3. Bütünleştirme (worktree kipinde): squash birleştirme + gerekirse yeniden doğrulama.
    note: dict | None = None
    if ws_path is not None and checkpoint is not None:
        with git_lock(project):
            try:
                workspace.ensure_integration(project, settings)
                merged = workspace.integrate(project, task.id, task.title, settings, commit=checkpoint["commit"])
            except IntegrationConflict as exc:
                return EXIT_INTEGRATION, (
                    f"{task_id}: {exc}.\n  next: agentnexus task attempt {task_id} --note \"merge conflict\"; have "
                    f"the implementing agent run 'agentnexus task sync {task_id}' in its workspace, resolve the "
                    "conflicts and finish again"), {"completed": False, "conflicts": exc.paths}
            post: dict | None = None
            if not merged["empty"] and merged["tree"] != checkpoint["tree"] and gates.tests_required(task, settings):
                command = list(settings["quality_gates"].get("test_command") or [])
                if not command:
                    last = next((e for e in reversed(task.evidence)
                                 if e.get("kind") == "test" and e.get("exit_code") == 0), None)
                    command = list(last.get("command", [])) if last else []
                if command:
                    integ_path = workspace.integration_path(state.canonical_root(project))
                    workspace.link_shared_paths(state.canonical_root(project), integ_path, settings)
                    try:
                        post = run_verification(command, integ_path, timeout)
                        if workspace.tree_of(integ_path, "HEAD") != merged["tree"] \
                                or workspace.dirty_paths(integ_path, None, settings):
                            raise VerifyError("integrated content changed during verification; verify again")
                    except VerifyError as exc:
                        workspace.rollback_integration(project, merged["previous"], settings)
                        return EXIT_ERROR, f"{task_id}: could not verify the integrated result: {exc}", {
                            "completed": False}
                    record_test_result(project, task, post, "after integration")
                    if post["exit_code"] != 0:
                        workspace.rollback_integration(project, merged["previous"], settings)
                        post.update({"phase": "integration", "fingerprint": merged["tree"]})
                        with store.transaction(f"task finish {task_id} (integration tests failed)") as board:
                            task = board.record_test(task_id, post,
                                                     max_attempts=settings["self_healing"]["max_attempts"],
                                                     now=now_utc(), session=session)
                            _write_board(project, board)
                        text = (f"{task_id}: passes alone but FAILS together with work integrated meanwhile "
                                f"(exit {post['exit_code']}, {task.evidence[-1]['id']}); the merge was undone")
                        if post.get("failing"):
                            text += "\n  failing: " + ", ".join(post["failing"][:10])
                        if task.state == FAILED:
                            return EXIT_LIMIT, text + "\n  correction limit reached: task marked failed.", {
                                "completed": False}
                        return EXIT_TESTS_FAILED, text + (
                            f"\n  next: agentnexus task attempt {task_id} --note \"fails after integration\"; have "
                            f"the implementing agent run 'agentnexus task sync {task_id}', fix and finish again"), {
                            "completed": False}
            note = {"commit": merged["commit"], "tree": merged["tree"], "previous": merged["previous"],
                    "source_commit": checkpoint["commit"], "empty": merged["empty"],
                    "post_tests": ({"exit_code": post["exit_code"], "command": post["command"],
                                    "duration_s": post["duration_s"]} if post else None)}

            # 4. Tamamla (kapılar aynı girdilerle yeniden değerlendirilir).
            try:
                with store.transaction(f"task finish {task_id}") as board:
                    board.record_note(task_id, "integration", note, now_utc())
                    results = board.complete(task_id, settings, session=session, now=now_utc(), fingerprint=fp,
                                             guards_observed=observed, changed=diff, scope_root=ws_path)
                    current = board.get(task_id)
                    current.workspace = {**(current.workspace or {}), "integrated": merged["commit"],
                                         "tree": checkpoint["tree"], "changed": (diff or [])[:500]}
                    _write_board(project, board)
            except Exception:
                # Görev tamamlanmadıysa (kapı, kilit, sahiplik… hangi nedenle olursa olsun) birleştirme de
                # kalmaz: tamamlanmamış işin commit'i bütünleştirme dalında bekleyip kullanıcıya uygulanamaz.
                if not merged["empty"]:
                    workspace.rollback_integration(project, merged["previous"], settings)
                raise
            applied = None
            if settings["integration"]["apply"] == "auto":
                applied = workspace.apply_to_user_branch(project, ws.get("base_branch"))
            removed = False
            if settings["workspace"]["cleanup"] == "on-complete":
                removed = workspace.remove_workspace(project, ws_path, settings)
                if removed:
                    with store.transaction(f"task finish {task_id} cleanup") as board:
                        current = board.get(task_id)
                        current.workspace = {**(current.workspace or {}), "removed": True}
        out.append(f"  integrated: {merged['commit'][:10]} on {workspace.INTEGRATION_BRANCH}"
                   + (" (already contained)" if merged["empty"] else "")
                   + (f"; post-merge tests passed ({post['duration_s']}s)" if post else ""))
        if applied is not None:
            out.append("  applied to your branch (fast-forward)" if applied.get("applied") else
                       f"  NOT applied to your branch: {applied.get('reason')} — run 'agentnexus integrate --apply' "
                       "when ready")
        else:
            pending = workspace.pending_count(state.canonical_root(project))
            if pending:
                out.append(f"  {pending} integrated commit(s) wait on {workspace.INTEGRATION_BRANCH}; the user "
                           "applies them with 'agentnexus integrate --apply'")
    else:
        with store.transaction(f"task finish {task_id}") as board:
            current_fp = fingerprint(project, board.get(task_id))
            results = board.complete(task_id, settings, session=session, now=now_utc(), fingerprint=current_fp,
                                     guards_observed=observed, changed=diff, scope_root=project)
            _write_board(project, board)
    task = store.load().get(task_id)
    metrics.record(project, "task_completed", task=task.id, agent=task.agent, session=session)
    warn = [r for r in results if r.status == gates.WARN]
    summary = f"{task.id} completed: {task.title}"
    closed = [ref for ref in task.fixes
              if any(f.get("status") == "resolved" and (f.get("resolved_by") or {}).get("task") == task.id
                     for f in store.load().get(ref.partition(":")[0]).findings if f["id"] == ref.partition(":")[2])]
    if closed:
        out.append(f"  findings closed with this task's evidence: {', '.join(closed)}")
    try:
        from agentnexus import learning
        out += ["  " + line for line in learning.harvest(project, task, store.load(), settings)]
    except Exception:   # görev zaten tamamlandı; öğrenme kaydı başarısız olsa da sonuç değişmez
        if learning.strict():
            raise
        pass
    try:
        append_memory(project, "progress.md", summary + "\n" + "\n".join(
            [line.strip() for line in out] + [f"{r.gate}: {r.detail}" for r in results if r.status != gates.SKIP]))
        refresh_architecture(project, settings)
    except OSError:
        pass
    shown = warn if run_tests else results   # `finish`: kısa çıktı; `complete`: tüm kapılar (v0.2.x biçimi)
    text = "\n".join([f"Completed {task.id}:" if not run_tests else f"Completed {task.id}"] + out
                     + _gate_lines(shown))
    return EXIT_OK, text, {"completed": True, "task": _summary(task), "gates": [r.to_dict() for r in results],
                           "integration": note}


def finish(args: argparse.Namespace, store: TaskStore, session: str | None, run_tests: bool = True) -> int:
    from agentnexus.cli_tasks import _emit

    project = Path(args.project_dir)
    settings = load_settings(project)
    ids = list(getattr(args, "task_ids", None) or [args.task_id])
    worst, texts, data = EXIT_OK, [], []
    for task_id in ids:
        try:
            code, text, info = finish_one(project, store, task_id, session, settings, run_tests=run_tests,
                                          timeout=getattr(args, "timeout", 1200.0))
        except GateError as exc:
            code, text = EXIT_GATE, "\n".join([f"Cannot complete {task_id}:"] + _gate_lines(exc.results))
            info = {"completed": False, "gates": [r.to_dict() for r in exc.results]}
        except AttemptLimitError as exc:
            code, text, info = EXIT_LIMIT, f"agentnexus: {exc}", {"completed": False}
        except VerifyError as exc:
            code, text, info = EXIT_ERROR, f"agentnexus: verify: {exc}", {"completed": False}
        except (TaskError, WorkspaceError, state.StateError) as exc:
            code, text, info = EXIT_ERROR, f"{task_id}: {exc}", {"completed": False}
        texts.append(text)
        data.append({"id": task_id, "exit": code, **info})
        worst = max(worst, code) if code != EXIT_OK else worst
    payload = data[0] if len(data) == 1 and not getattr(args, "task_ids", None) else {"results": data}
    _emit(args, payload, "\n".join(texts))
    return worst


# --- sync / waive --------------------------------------------------------------------

def sync(args: argparse.Namespace, store: TaskStore) -> int:
    project = Path(args.project_dir)
    settings = load_settings(project)
    task = store.load().get(args.task_id)
    ws = ws_of(task)
    if not ws or not Path(ws["path"]).is_dir():
        print(f"{task.id} has no task workspace; nothing to sync")
        return EXIT_OK
    path = Path(ws["path"])
    workspace.checkpoint(path, f"{task.id}: checkpoint before sync", settings)
    with git_lock(project):
        workspace.ensure_integration(project, settings)
    conflicts = workspace.sync_task_branch(path, settings)
    if conflicts:
        print(f"{task.id}: merged {workspace.INTEGRATION_BRANCH} into the task branch with CONFLICTS in: "
              + ", ".join(conflicts[:20]) + f"\n  resolve them in {path} (edit the files, remove the conflict "
              "markers), then run the tests; AgentNexus commits the resolution when you verify")
        return EXIT_INTEGRATION
    print(f"{task.id}: task branch now contains the latest integrated work")
    return EXIT_OK


# --- brief ---------------------------------------------------------------------------

def add_flow_parsers(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("brief", help="one compact snapshot for the orchestrator: project, tests, workspace, "
                                     "interrupted/active/ready tasks")
    p.add_argument("--project-dir", type=Path, default=None)
    p.add_argument("--session", default=None)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("integrate", help="status of integrated work; --apply fast-forwards your branch to it")
    p.add_argument("--project-dir", type=Path, default=None)
    p.add_argument("--apply", action="store_true", help="fast-forward the current branch (never forces; your "
                                                        "uncommitted changes are never overwritten)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("workspace", help="task workspaces (git worktrees)")
    wsub = p.add_subparsers(dest="workspace_command", required=True)
    q = wsub.add_parser("list", help="task workspaces and their state")
    q.add_argument("--project-dir", type=Path, default=None)
    q.add_argument("--json", action="store_true")
    q = wsub.add_parser("prune", help="remove CLEAN workspaces of completed tasks (branches are kept)")
    q.add_argument("--project-dir", type=Path, default=None)


def workspace_summary(project: Path, settings: dict, probe: bool = False) -> dict:
    """`probe`: bu sürecin worktree oluşturup oluşturamayacağını da dene (`.git/worktrees` altında
    anlık bir dizin oluşturup kaldırır). Salt-okunur komutlar (status, doctor) denemez."""
    root = state.canonical_root(project)
    wanted = settings["workspace"]["mode"]
    reason = None if wanted == "shared" else workspace.unsupported_reason(root)
    if probe and wanted != "shared" and reason is None:
        reason = workspace.worktree_write_blocked(root)
    usable = wanted != "shared" and reason is None
    info = {"mode": "worktree" if usable else "shared",
            "reason": "workspace.mode is 'shared'" if wanted == "shared" else reason,
            "apply": settings["integration"]["apply"], "pending": 0, "base_branch": None}
    if usable:
        info["base_branch"] = workspace.current_branch(root)
        info["pending"] = workspace.pending_count(root)
    return info


def cmd_brief(args: argparse.Namespace) -> int:
    from datetime import timedelta

    from agentnexus.cli_tasks import _line, _session, _summary, json_text, resolve_project_dir
    from agentnexus.detect import detect

    project = resolve_project_dir(args.project_dir)
    args.project_dir = project
    session = _session(args)
    settings = load_settings(project)
    board = TaskStore(project).load()
    now = now_utc()
    stale = timedelta(minutes=settings["recovery"]["stale_after_minutes"])
    interrupted = board.interrupted(session, now, stale)
    elsewhere = board.active_elsewhere(session, now, stale)
    active = [t for t in board.active() if t not in interrupted and t not in elsewhere]
    ready = board.parallel_batch()
    counts: dict[str, int] = {}
    for t in board.tasks.values():
        counts[t.state] = counts.get(t.state, 0) + 1
    ws = workspace_summary(project, settings, probe=True)
    cmd = settings["quality_gates"].get("test_command")
    kind = detect(project).get("kind")
    if kind != "initialized":
        message = (f"project: {project} ({kind}) — AgentNexus is not initialised here. Use /nexus (it asks before "
                   "creating project memory) or run 'agentnexus init'")
        print(json_text({"project": str(project), "kind": kind, "initialized": False}) if args.json else message)
        return EXIT_ERROR
    from agentnexus.detect import temporary_workspace as _temporary
    data = {"project": str(project), "kind": kind, "temporary_workspace": _temporary(project),
            "test_command": cmd, "workspace": ws, "counts": counts,
            "interrupted": [_summary(t) for t in interrupted], "active_elsewhere": [_summary(t) for t in elsewhere],
            "active": [_summary(t) for t in active], "ready": [_summary(t) for t in ready],
            "max_attempts": settings["self_healing"]["max_attempts"]}
    if args.json:
        print(json_text(data))
        return EXIT_OK
    lines = [f"project: {project} ({kind})",
             "tests: " + (f"`{shlex.join(cmd)}` (pinned)" if cmd else "NOT PINNED — the implementing agent runs "
                          "'agentnexus task verify <ID> -- <command>'"),
             "workspace: " + ("one git worktree per task" if ws["mode"] == "worktree"
                              else f"shared project directory ({ws['reason']})")
             + (f"; {ws['pending']} integrated commit(s) not yet applied to '{ws['base_branch']}' "
                f"(apply={ws['apply']})" if ws["pending"] else ""),
             "tasks: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")]
    from agentnexus.detect import temporary_workspace
    temp = temporary_workspace(project)
    if temp:
        lines.insert(1, f"WARNING: {temp['reason']}")
    try:   # yalnız kullanıcının bir kararı bekleniyorsa tek satır (aksi hâlde hiçbir şey eklenmez)
        from agentnexus import learning
        if learning.enabled(settings) and learning.LearningStore(project, settings).exists():
            learned = learning.summary(project, settings)
            if learned["awaiting_approval"] or learned["conflicting"]:
                lines.append("learning: tell the user that "
                             + ", ".join(learned["awaiting_approval"] + learned["conflicting"])
                             + " wait(s) for their decision ('agentnexus learn list', then 'agentnexus learn "
                             "approve|reject <ID>' in their own terminal)")
    except Exception:
        if learning.strict():
            raise
        pass

    def described(t) -> str:
        holder = board.current_claim(t)
        return _line(t) + (f"  [being worked on by {holder.get('agent_type') or 'an agent'} "
                           f"{str(holder.get('agent_id'))[:8]} — do not delegate again]" if holder else "")

    for label, items in (("INTERRUPTED (verify before anything new: agentnexus task recover --apply)", interrupted),
                         ("active in ANOTHER live session (do not touch)", elsewhere),
                         ("active in this session", active), ("ready now (conflict-free batch)", ready)):
        if items:
            lines.append(f"{label}:")
            lines += [described(t) if items is active else _line(t) for t in items]
    print("\n".join(lines))
    return EXIT_OK


def cmd_integrate(args: argparse.Namespace) -> int:
    from agentnexus.cli_tasks import json_text, resolve_project_dir

    project = resolve_project_dir(args.project_dir)
    settings = load_settings(project)
    root = state.canonical_root(project)
    reason = workspace.unsupported_reason(root)
    if reason is not None:
        print(f"nothing to integrate: {reason}")
        return EXIT_OK
    branch = workspace.current_branch(root)
    pending = workspace.pending_count(root, branch)
    data: dict = {"branch": branch, "integration_branch": workspace.INTEGRATION_BRANCH, "pending": pending,
                  "apply": settings["integration"]["apply"]}
    if args.apply:
        with git_lock(project):
            result = workspace.apply_to_user_branch(root, branch)
        data["result"] = result
        if args.json:
            print(json_text(data))
        elif result.get("applied"):
            print(f"applied {result['applied_commits']} commit(s) to '{branch}' (fast-forward)")
        else:
            print(f"not applied: {result.get('reason')}"
                  + ("" if not pending else
                     f"\n{pending} commit(s) remain on {workspace.INTEGRATION_BRANCH}; nothing in your working "
                     "tree was changed"))
        return EXIT_OK if (result.get("applied") or not pending) else EXIT_ERROR
    if args.json:
        print(json_text(data))
    else:
        print(f"{pending} integrated commit(s) on {workspace.INTEGRATION_BRANCH} not yet in '{branch}'"
              + (" — apply with: agentnexus integrate --apply" if pending else ""))
    return EXIT_OK


def cmd_workspace(args: argparse.Namespace) -> int:
    from agentnexus.cli_tasks import json_text, resolve_project_dir

    project = resolve_project_dir(args.project_dir)
    root = state.canonical_root(project)
    store = TaskStore(project)
    board = store.load()
    rows = []
    for task in board.tasks.values():
        ws = ws_of(task)
        if not ws:
            continue
        path = Path(ws.get("path", ""))
        rows.append({"task": task.id, "state": task.state, "path": str(path), "branch": ws.get("branch"),
                     "exists": path.is_dir(), "integrated": ws.get("integrated")})
    if args.workspace_command == "list":
        if args.json:
            print(json_text({"workspaces": rows}))
        else:
            print("\n".join(f"  {r['task']} {r['state']:<9} {'present' if r['exists'] else 'removed'}  "
                            f"{r['branch']}  {r['path']}" for r in rows) or "No task workspaces.")
        return EXIT_OK
    removed, kept = [], []
    with git_lock(project):
        for row in rows:
            if row["state"] != COMPLETED or not row["exists"]:
                continue
            if workspace.remove_workspace(root, Path(row["path"]), load_settings(project)):
                removed.append(row["task"])
            else:
                kept.append(row["task"])
        if removed:
            with store.transaction("workspace prune") as board:
                for task_id in removed:
                    task = board.get(task_id)
                    task.workspace = {**(task.workspace or {}), "removed": True}
    print(f"removed {len(removed)} clean workspace(s)" + (f": {', '.join(removed)}" if removed else "")
          + (f"; kept (uncommitted changes): {', '.join(kept)}" if kept else ""))
    return EXIT_OK
