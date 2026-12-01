"""`agentnexus state …`: durum dizinini göster, doğrula, onar, yedekle, dışa aktar, taşı."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from agentnexus import state
from agentnexus.fsutil import atomic_write_text, file_lock
from agentnexus.memory import CONFIG_FILENAME, MEMORY_DIRNAME
from agentnexus.tasks import TASKS_SCHEMA, Board, TaskError, TaskStore

EXIT_OK, EXIT_ERROR = 0, 1


def add_state_parser(sub: argparse._SubParsersAction) -> None:
    p_state = sub.add_parser("state", help="where task state lives; check, repair, back up, export, migrate")
    ssub = p_state.add_subparsers(dest="state_command", required=True)

    def common(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--project-dir", type=Path, default=None)
        return p

    p = common(ssub.add_parser("show", help="state directory, location, journal position"))
    p.add_argument("--json", action="store_true")
    p = common(ssub.add_parser("check", help="verify the journal chain and that the snapshot matches it"))
    p.add_argument("--json", action="store_true")
    common(ssub.add_parser("repair", help="rebuild the snapshot from the journal; set a damaged journal tail "
                                          "aside (nothing is deleted)"))
    p = common(ssub.add_parser("backup", help="copy snapshot and journal to a timestamped backup directory"))
    p.add_argument("--label", default="manual")
    p = common(ssub.add_parser("export", help="print the task board as JSON (or write it with --out)"))
    p.add_argument("--out", type=Path, default=None)
    common(ssub.add_parser("migrate", help="move v0.2.x state (.agentnexus/tasks.json) to the state directory"))
    p = common(ssub.add_parser("location", help="keep the state in the user directory (default) or inside "
                                                "the project; your own terminal only"))
    p.add_argument("where", choices=state.LOCATIONS)


def _report(store: TaskStore) -> dict:
    """Günlük zinciri ve anlık görüntü tutarlılığı (salt okunur)."""
    journal = store.journal_path
    records, good = state.read_journal(journal)
    size = journal.stat().st_size if journal.is_file() else 0
    problems: list[str] = []
    if size > good:
        problems.append(f"journal has {size - good} byte(s) after the last valid record (interrupted write or "
                        "damage); 'agentnexus state repair' sets them aside")
    ref: dict = {}
    snapshot_ok = False
    if store.path.is_file():
        try:
            data = json.loads(store.path.read_text(encoding="utf-8"))
            Board.from_data(data)
            ref = data.get("journal") if isinstance(data.get("journal"), dict) else {}
            snapshot_ok = True
        except (OSError, ValueError, TaskError) as exc:
            problems.append(f"snapshot unreadable: {exc}")
    last = records[-1] if records else None
    if snapshot_ok and last and (ref.get("seq"), ref.get("sha")) != (last["seq"], last["sha"]):
        if ref.get("seq", 0) < last["seq"]:
            problems.append(f"snapshot is behind the journal (seq {ref.get('seq')} < {last['seq']}); it is "
                            "rebuilt from the journal automatically on the next read")
        else:
            problems.append(f"snapshot is ahead of the journal (seq {ref.get('seq')} > {last['seq']}): journal "
                            "records were lost; the next write re-seeds the journal from the snapshot")
    if snapshot_ok and not last and store.path.is_file():
        problems.append("no journal yet; the next write seeds it from the snapshot")
    if not snapshot_ok and not last and store.exists() and not store._has_legacy():
        problems.append("neither snapshot nor journal is readable; restore from the backups directory")
    return {
        "project": str(state.canonical_root(store.project_dir)),
        "location": state.location(store.project_dir),
        "state_dir": str(store.dir),
        "snapshot": str(store.path) if store.path.is_file() else None,
        "journal_records": len(records),
        "journal_seq": last["seq"] if last else 0,
        "journal_bytes": size,
        "legacy_state_pending_migration": store._has_legacy() and not store.path.is_file(),
        "problems": problems,
    }


def cmd_state(args: argparse.Namespace) -> int:
    from agentnexus.cli_tasks import _is_interactive, resolve_project_dir

    project = resolve_project_dir(args.project_dir)
    store = TaskStore(project)
    cmd = args.state_command
    try:
        if cmd in ("show", "check"):
            report = _report(store)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print(f"project:   {report['project']}")
                print(f"location:  {report['location']}  ({report['state_dir']})")
                print(f"journal:   {report['journal_records']} record(s), seq {report['journal_seq']}, "
                      f"{report['journal_bytes']} bytes")
                if report["legacy_state_pending_migration"]:
                    print("legacy:    v0.2.x state found in the project; it is migrated on the next task "
                          "command (or run 'agentnexus state migrate')")
                for problem in report["problems"]:
                    print(f"problem:   {problem}")
                if cmd == "check" and not report["problems"]:
                    print("ok: journal chain is intact and the snapshot matches it")
            hard = [p for p in report["problems"] if "no journal yet" not in p]
            return EXIT_ERROR if (cmd == "check" and hard) else EXIT_OK
        if cmd == "repair":
            with store._lock():
                moved = state.repair_journal(store.journal_path)
                board, last, reseed = store._load()
                store._commit(board, {}, -1, last, True if reseed else False, "repair")
            print(f"repaired: {moved} damaged byte(s) set aside; snapshot rewritten from "
                  f"{'the snapshot (journal re-seeded)' if reseed else 'the journal'}; {len(board.tasks)} task(s)")
            return EXIT_OK
        if cmd == "backup":
            target = state.backup(project, args.label)
            print(f"backup written to {target}")
            return EXIT_OK
        if cmd == "export":
            text = json.dumps({"schema": TASKS_SCHEMA, **store.load().to_data()}, indent=2, ensure_ascii=False) + "\n"
            if args.out is None:
                sys.stdout.write(text)
            else:
                atomic_write_text(args.out, text)
                print(f"exported to {args.out}")
            return EXIT_OK
        if cmd == "migrate":
            with store._lock():
                backup = store.migrate_legacy()
            if backup is None:
                print("nothing to migrate (no v0.2.x state in the project, or state already migrated)")
            else:
                print(f"migrated to {store.dir}\nbackup of the previous files: {backup}\n"
                      f"previous files kept in {state.legacy_dir(project) / 'legacy'}")
            return EXIT_OK
        if cmd == "location":
            if not _is_interactive():
                print("agentnexus: 'state location' moves the authoritative task state and must be run by you "
                      "in your own terminal (not from inside a Claude Code session, a script or a pipe).",
                      file=sys.stderr)
                return EXIT_ERROR
            return _relocate(project, store, args.where)
    except (TaskError, state.StateError, OSError) as exc:
        print(f"agentnexus: error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def _relocate(project: Path, store: TaskStore, where: str) -> int:
    """Veriyi hazırla, eski hedefi arşivle, en son etkin konumu yayımla."""
    import shutil
    import tempfile
    from agentnexus.fsutil import _fsync_dir, safe_join

    if os.environ.get(state.STATE_DIR_ENV, "").strip() or os.environ.get(state.LOCATION_ENV, "").strip():
        print("agentnexus: unset AGENTNEXUS_STATE and AGENTNEXUS_STATE_DIR before moving state", file=sys.stderr)
        return EXIT_ERROR
    root = state.canonical_root(project)
    config = safe_join(root, f"{MEMORY_DIRNAME}/{CONFIG_FILENAME}")
    if not config.is_file():
        print(f"agentnexus: error: {config} not found (run 'agentnexus init')", file=sys.stderr)
        return EXIT_ERROR
    with state.project_lock(project):
        current = state.location(project)
        if current == where:
            print(f"state is already kept in the {where} location ({store.dir})")
            return EXIT_OK
        source = state.ensure_state_dir(project)
        target = (root / MEMORY_DIRNAME if where == "project" else
                  state.user_dir() / "projects" / state.project_id(project))
        with state.data_locks(source, target):
            board, _, _ = store._load()
            if board.active():
                print("agentnexus: cannot move state while tasks are active; complete or recover them first",
                      file=sys.stderr)
                return EXIT_ERROR
            store.migrate_legacy()
            files = state.data_files(source)
            if files:
                state._backup_files(source, f"before-move-to-{where}")
            # Config belleğiyle eşzamanlı config/memory komutları da kaybolmasın.
            with file_lock(config.parent / "memory.lock"):
                raw = json.loads(config.read_text(encoding="utf-8"))
                raw["state"] = {"location": where}
                with tempfile.TemporaryDirectory(prefix=".state-move-", dir=target) as temporary:
                    staged = Path(temporary)
                    for rel in files:
                        destination = staged / rel
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with open(source / rel, "rb") as reader, open(destination, "wb") as writer:
                            shutil.copyfileobj(reader, writer)
                            writer.flush()
                            shutil.copystat(source / rel, destination)
                            os.fsync(writer.fileno())
                    # Kilit dosyaları yerinde kalır: bekleyen süreç eski inode'da kalmasın.
                    stamp = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                             + "-" + staged.name.removeprefix(".state-move-"))
                    for rel in state.data_files(target):
                        old = target / rel
                        archive = (target / f"learning.before-move-{stamp}" / Path(*rel.parts[1:])
                                   if rel.parts[0] == state.LEARNING_DIRNAME else
                                   target / f"{rel.name}.before-move-{stamp}")
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(old, archive)
                        _fsync_dir(archive.parent)
                    for rel in files:
                        destination = safe_join(target, rel.as_posix())
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(staged / rel, destination)
                        _fsync_dir(destination.parent)
                    # Önceki kopya hâlâ tamdır. Buraya kadarki hata/çökmede kaynak esas kalır.
                    atomic_write_text(config, json.dumps(raw, indent=2) + "\n")
    print(f"state location: {where} ({target})\nthe previous copy was left in {source} (see its "
          "backups directory); it is no longer used")
    return EXIT_OK
