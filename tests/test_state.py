"""Durum katmanı: proje dışı durum dizini, günlük, çökme kurtarma, v0.2.x geçişi."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from agentnexus import state
from agentnexus.cli import main
from agentnexus.detect import find_project_root
from agentnexus.memory import init_project
from agentnexus.tasks import Board, TaskError, TaskStore

from conftest import state_file


def at(minute: int = 0) -> datetime:
    return datetime(2026, 11, 27, 12, minute, tzinfo=timezone.utc)


def run(*argv) -> int:
    return main([str(a) for a in argv])


@pytest.fixture
def proj(project):
    init_project(project)
    return project


def add(store: TaskStore, title: str, minute: int = 0) -> None:
    with store.transaction(f"add {title}") as board:
        board.add(title, now=at(minute))


# --- konum --------------------------------------------------------------------

def test_state_lives_outside_the_project_by_default(proj, isolated_home):
    add(TaskStore(proj), "a")
    assert not (proj / ".agentnexus" / "tasks.json").exists()
    assert not (proj / ".agentnexus" / "journal.jsonl").exists()
    directory = state.state_dir(proj)
    assert isolated_home in directory.parents and directory.parent.name == "projects"
    assert (directory / "tasks.json").is_file() and (directory / "journal.jsonl").is_file()
    meta = json.loads((directory / "project.json").read_text(encoding="utf-8"))
    assert meta["project_path"] == str(proj.resolve())


def test_two_projects_never_share_a_state_directory(tmp_path):
    a, b = tmp_path / "one" / "app", tmp_path / "two" / "app"   # aynı klasör adı, farklı yol
    for p in (a, b):
        p.mkdir(parents=True)
        init_project(p)
    add(TaskStore(a), "only in a")
    assert state.state_dir(a) != state.state_dir(b)
    assert [t.title for t in TaskStore(a).load().tasks.values()] == ["only in a"]
    assert TaskStore(b).load().tasks == {}


def test_project_location_keeps_state_in_the_project(proj, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_STATE", "project")
    add(TaskStore(proj), "a")
    assert (proj / ".agentnexus" / "tasks.json").is_file()
    assert (proj / ".agentnexus" / "journal.jsonl").is_file()


def test_location_can_be_set_in_the_project_config(proj):
    config = proj / ".agentnexus" / "config.json"
    raw = json.loads(config.read_text(encoding="utf-8"))
    raw["state"] = {"location": "project"}
    config.write_text(json.dumps(raw), encoding="utf-8")
    assert state.location(proj) == "project" and state.state_dir(proj) == proj.resolve() / ".agentnexus"


def test_worktree_paths_resolve_to_the_main_project(proj):
    inside = proj / ".agentnexus" / "worktrees" / "T-0001" / "src" / "pkg"
    inside.mkdir(parents=True)
    # İzlenen `.agentnexus/config.json` worktree'de de bulunabilir: kök yine asıl projedir.
    (proj / ".agentnexus" / "worktrees" / "T-0001" / ".agentnexus").mkdir()
    (proj / ".agentnexus" / "worktrees" / "T-0001" / ".agentnexus" / "config.json").write_text("{}", encoding="utf-8")
    assert state.canonical_root(inside) == proj.resolve()
    assert find_project_root(inside) == proj.resolve()
    assert state.state_dir(inside) == state.state_dir(proj)


# --- günlük ve kurtarma -------------------------------------------------------

def test_journal_is_a_checksummed_chain_that_replays_to_the_snapshot(proj):
    store = TaskStore(proj)
    for i in range(5):
        add(store, f"task {i}", i)
    with store.transaction("start") as board:
        board.start("T-0002", session="s", now=at(9))
    records, good = state.read_journal(store.journal_path)
    assert [r["seq"] for r in records] == [1, 2, 3, 4, 5, 6]
    assert good == store.journal_path.stat().st_size
    assert "board" in records[0] and "board" not in records[1]      # ilk kayıt tam, sonrakiler fark
    assert [t["id"] for t in records[5]["tasks"]] == ["T-0002"]     # yalnız değişen görev yazılır
    rebuilt = state.replay(records)
    snapshot = json.loads(store.path.read_text(encoding="utf-8"))
    assert list(rebuilt["tasks"].values()) == snapshot["tasks"]
    assert snapshot["journal"] == {"seq": 6, "sha": records[-1]["sha"]}


def test_a_transaction_that_changes_nothing_writes_nothing(proj):
    store = TaskStore(proj)
    add(store, "a")
    size = store.journal_path.stat().st_size
    with store.transaction("noop"):
        pass
    assert store.journal_path.stat().st_size == size


def test_crash_between_journal_and_snapshot_is_recovered_from_the_journal(proj):
    store = TaskStore(proj)
    add(store, "a")
    old_snapshot = store.path.read_bytes()
    add(store, "b", 1)                      # günlüğe yazıldı…
    store.path.write_bytes(old_snapshot)    # …ama anlık görüntü eski kaldı (çökme)
    assert sorted(TaskStore(proj).load().tasks) == ["T-0001", "T-0002"]
    add(store, "c", 2)                      # sonraki yazım anlık görüntüyü de düzeltir
    assert len(json.loads(store.path.read_text(encoding="utf-8"))["tasks"]) == 3


def test_corrupt_snapshot_is_rebuilt_from_the_journal(proj):
    store = TaskStore(proj)
    add(store, "a")
    add(store, "b", 1)
    store.path.write_text("{broken", encoding="utf-8")
    assert sorted(store.load().tasks) == ["T-0001", "T-0002"]
    assert run("state", "repair", "--project-dir", proj) == 0
    assert len(json.loads(store.path.read_text(encoding="utf-8"))["tasks"]) == 2


def test_torn_journal_tail_is_ignored_and_set_aside_not_deleted(proj):
    store = TaskStore(proj)
    add(store, "a")
    with open(store.journal_path, "ab") as handle:
        handle.write(b'{"seq": 2, "half written')            # yazma sırasında güç kesildi
    assert list(store.load().tasks) == ["T-0001"]
    add(store, "b", 1)
    corrupt = list(store.dir.glob("journal.corrupt-*"))
    assert len(corrupt) == 1 and corrupt[0].read_bytes() == b'{"seq": 2, "half written'
    records, good = state.read_journal(store.journal_path)
    assert [r["seq"] for r in records] == [1, 2] and good == store.journal_path.stat().st_size


def test_tampered_journal_record_breaks_the_chain_and_is_reported(proj, capsys):
    store = TaskStore(proj)
    for i in range(3):
        add(store, f"t{i}", i)
    lines = store.journal_path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace("t1", "tX")
    store.journal_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert run("state", "check", "--project-dir", proj, "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert report["journal_records"] == 1 and any("after the last valid record" in p for p in report["problems"])
    # Anlık görüntü günlükten ileride: pano korunur, sonraki yazım günlüğü yeniden tohumlar.
    assert len(store.load().tasks) == 3
    add(store, "t3", 5)
    records, _ = state.read_journal(store.journal_path)
    assert len(state.replay(records)["tasks"]) == 4
    assert run("state", "check", "--project-dir", proj) == 0


def test_lost_journal_is_reseeded_from_the_snapshot(proj):
    store = TaskStore(proj)
    add(store, "a")
    add(store, "b", 1)
    os.replace(store.journal_path, store.dir / "journal.lost")
    assert len(store.load().tasks) == 2
    add(store, "c", 2)
    records, _ = state.read_journal(store.journal_path)
    assert "board" in records[0] and len(state.replay(records)["tasks"]) == 3


def test_unreadable_state_is_an_error_not_an_empty_board(proj):
    store = TaskStore(proj)
    add(store, "a")
    store.path.write_text("{broken", encoding="utf-8")
    store.journal_path.write_text("{broken\n", encoding="utf-8")
    with pytest.raises(TaskError, match="not valid JSON"):
        store.load()


def test_journal_rotation_keeps_the_archive_and_continues(proj, monkeypatch):
    monkeypatch.setattr(state, "JOURNAL_ROTATE_BYTES", 2000)
    store = TaskStore(proj)
    for i in range(12):
        add(store, f"task number {i}", i)
    archives = sorted(store.dir.glob("journal-*.jsonl"))
    assert archives, "journal should have rotated"
    records, _ = state.read_journal(store.journal_path)
    assert "board" in records[0] and records[0]["op"] == "checkpoint"
    assert len(state.replay(records)["tasks"]) == 12 == len(store.load().tasks)


def test_journal_records_who_made_the_change(proj, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "sess-1")
    monkeypatch.setenv("AGENTNEXUS_AGENT_ID", "a1b2")
    monkeypatch.setenv("AGENTNEXUS_AGENT_TYPE", "nexus-developer")
    add(TaskStore(proj), "a")
    record = state.read_journal(TaskStore(proj).journal_path)[0][-1]
    assert record["actor"] == {"session": "sess-1", "agent_id": "a1b2", "agent_type": "nexus-developer"}
    assert record["op"] == "add a"


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="POSIX permissions; not meaningful for root")
def test_unwritable_state_directory_gives_actionable_error(proj, isolated_home):
    user = isolated_home / ".agentnexus"
    user.mkdir()
    user.chmod(0o500)
    try:
        with pytest.raises(TaskError, match="state location project"):
            add(TaskStore(proj), "a")
    finally:
        user.chmod(0o700)


# --- v0.2.x geçişi ------------------------------------------------------------

def legacy_board() -> str:
    board = Board()
    board.add("old task", now=at())
    board.add("second", now=at(1), depends_on=["T-0001"])
    board.start("T-0001", session="s", now=at(2))
    data = json.loads(board.to_json())
    data["schema"] = 1
    for task in data["tasks"]:               # v0.2.1 görevlerinde bu alanlar yoktu
        for name in ("kind", "claim", "workspace"):
            task.pop(name)
    return json.dumps(data, indent=2)


def test_legacy_state_is_readable_before_and_migrated_on_first_write(proj):
    legacy = proj / ".agentnexus"
    (legacy / "tasks.json").write_text(legacy_board(), encoding="utf-8")
    (legacy / "metrics.jsonl").write_text('{"event": "x"}\n', encoding="utf-8")
    (legacy / "guard-state.json").write_text('{"sessions": {}}', encoding="utf-8")
    store = TaskStore(proj)
    assert sorted(store.load().tasks) == ["T-0001", "T-0002"]       # salt okuma taşımaz
    assert (legacy / "tasks.json").is_file() and not store.path.exists()

    with store.transaction("first write") as board:
        board.add("new", now=at(5))
    tasks = store.load().tasks
    assert sorted(tasks) == ["T-0001", "T-0002", "T-0003"] and tasks["T-0001"].state == "running"
    assert tasks["T-0001"].kind == "change" and tasks["T-0001"].claim is None
    # Eski dosyalar silinmedi: proje içinde `legacy/` altında ve durum dizininde yedekte.
    assert not (legacy / "tasks.json").exists()
    assert json.loads((legacy / "legacy" / "tasks.json").read_text(encoding="utf-8"))["schema"] == 1
    assert (legacy / "legacy" / "metrics.jsonl").is_file() and (legacy / "STATE.md").is_file()
    backups = list((store.dir / "backups").glob("*-legacy-v0.2"))
    assert len(backups) == 1 and (backups[0] / "tasks.json").read_text(encoding="utf-8") == legacy_board()
    assert state_file(proj, "metrics.jsonl").read_text(encoding="utf-8") == '{"event": "x"}\n'
    records, _ = state.read_journal(store.journal_path)
    assert records[0]["op"] == "migrate" and len(records) == 2


def test_migrate_command_is_explicit_and_idempotent(proj, capsys):
    (proj / ".agentnexus" / "tasks.json").write_text(legacy_board(), encoding="utf-8")
    assert run("state", "show", "--project-dir", proj) == 0
    assert "migrated on the next task command" in capsys.readouterr().out
    assert run("state", "migrate", "--project-dir", proj) == 0
    assert "migrated to" in capsys.readouterr().out
    assert run("state", "migrate", "--project-dir", proj) == 0
    assert "nothing to migrate" in capsys.readouterr().out
    assert run("task", "list", "--project-dir", proj) == 0
    assert "old task" in capsys.readouterr().out


def test_corrupt_legacy_state_is_not_migrated_or_moved(proj):
    legacy = proj / ".agentnexus" / "tasks.json"
    legacy.write_text("{broken", encoding="utf-8")
    with pytest.raises(TaskError):
        add(TaskStore(proj), "a")
    assert legacy.read_text(encoding="utf-8") == "{broken" and not TaskStore(proj).path.exists()


# --- komutlar -----------------------------------------------------------------

def test_backup_and_export_commands(proj, capsys, tmp_path):
    assert run("state", "backup", "--project-dir", proj) == 1          # henüz durum yok
    capsys.readouterr()
    run("task", "add", "a", "--project-dir", proj)
    capsys.readouterr()
    assert run("state", "backup", "--project-dir", proj, "--label", "before release") == 0
    target = capsys.readouterr().out.strip().removeprefix("backup written to ")
    assert sorted(os.listdir(target)) == ["journal.jsonl", "tasks.json"]
    out = tmp_path / "board.json"
    assert run("state", "export", "--project-dir", proj, "--out", out) == 0
    assert [t["title"] for t in json.loads(out.read_text(encoding="utf-8"))["tasks"]] == ["a"]


def test_location_change_is_refused_outside_an_interactive_terminal(proj, capsys):
    assert run("state", "location", "project", "--project-dir", proj) == 1
    assert "your own terminal" in capsys.readouterr().err


def test_location_change_moves_state_and_keeps_the_old_copy(proj, monkeypatch, capsys):
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    run("task", "add", "a", "--project-dir", proj)
    outside = state.state_dir(proj)
    assert run("state", "location", "project", "--project-dir", proj) == 0
    assert state.location(proj) == "project"
    assert (proj / ".agentnexus" / "tasks.json").is_file() and (outside / "tasks.json").is_file()
    run("task", "add", "b", "--project-dir", proj)
    capsys.readouterr()
    assert run("task", "list", "--project-dir", proj, "--json") == 0
    assert [t["title"] for t in json.loads(capsys.readouterr().out)["tasks"]] == ["a", "b"]
    assert run("state", "check", "--project-dir", proj) == 0


# --- bağımsız güvenlik incelemesinin bulguları (regresyon) ------------------------------

def test_location_round_trip_does_not_bring_back_old_state(proj, monkeypatch, capsys):
    """YÜKSEK: kullanıcı → proje → kullanıcı taşımasında hedefte kalan eski günlük yeniden oynatılıyor,
    arada eklenen görev sessizce kayboluyordu."""
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    for title in ("A", "A2", "A3"):
        run("task", "add", title, "--project-dir", proj)
    assert run("state", "location", "project", "--project-dir", proj) == 0
    run("task", "add", "B", "--project-dir", proj)
    assert run("state", "location", "user", "--project-dir", proj) == 0
    run("task", "add", "C", "--project-dir", proj)
    capsys.readouterr()
    assert run("task", "list", "--project-dir", proj, "--json") == 0
    assert [t["title"] for t in json.loads(capsys.readouterr().out)["tasks"]] == ["A", "A2", "A3", "B", "C"]
    store = TaskStore(proj)
    assert run("state", "check", "--project-dir", proj) == 0
    assert not list(store.dir.glob("journal.corrupt-*"))                     # zincir hiç bozulmadı
    assert list(store.dir.glob("journal.jsonl.before-move-*"))              # eski kopya arşivlendi, silinmedi


def test_crash_right_after_journal_rotation_keeps_the_newest_state(proj, monkeypatch):
    """Döndürmeden sonra, anlık görüntü yazılmadan süreç ölürse yeni günlük esas alınmalı."""
    monkeypatch.setattr(state, "JOURNAL_ROTATE_BYTES", 1500)
    store = TaskStore(proj)
    add(store, "first", 0)
    snapshot_before = store.path.read_bytes()
    for i in range(1, 8):
        before = store.path.read_bytes()
        add(store, f"task number {i}", i)
        if list(store.dir.glob("journal-*.jsonl")):
            snapshot_before = before                                         # döndürmeyi tetikleyen yazımdan önceki hâl
            break
    assert list(store.dir.glob("journal-*.jsonl")), "journal should have rotated"
    expected = sorted(store.load().tasks)
    store.path.write_bytes(snapshot_before)                                  # çökme: anlık görüntü eski kaldı
    assert sorted(TaskStore(proj).load().tasks) == expected
    records, _ = state.read_journal(store.journal_path)
    assert records[0]["seq"] > 1                                             # sıra numarası arşivden sürüyor
