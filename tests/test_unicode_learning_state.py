"""Unicode kapsam kimliği ve öğrenme durumu yaşam döngüsü regresyonları."""
from __future__ import annotations

import json
import os
import stat
import threading
import unicodedata
from pathlib import Path

import pytest

from agentnexus import gates, guards, learning, state
from agentnexus.cli import main
from agentnexus.cli_state import _relocate
from agentnexus.memory import init_project
from agentnexus.tasks import Board, ConflictError, Task, TaskStore, now_utc, scopes_overlap


@pytest.fixture
def initialized(project):
    init_project(project)
    return project


def add_rule(project, text="Keep values as integer cents"):
    store = learning.LearningStore(project)
    with store.transaction() as book:
        rule = book.propose(text=text, kind="convention", source="user", files=["value.py"], roles=[],
                            evidence={"kind": "user-terminal"}, root=project)["rule"]
    return rule["id"]


def move(project, location):
    return _relocate(project, TaskStore(project), location)


@pytest.mark.parametrize("name", ["café.py", "İşlem/öğe.py", "가/각.py"])
def test_unicode_aliases_cannot_be_scheduled_as_parallel_writers(name):
    alternate = unicodedata.normalize("NFD", name)
    assert name != alternate and scopes_overlap(name, alternate)
    board = Board()
    first, _ = board.add("first", files=[name], now=now_utc())
    second, _ = board.add("second", files=[alternate], now=now_utc())
    board.start(first.id, session="a", now=now_utc())
    with pytest.raises(ConflictError):
        board.start(second.id, session="b", now=now_utc())


@pytest.mark.parametrize("declared,changed", [("src/App.py", "src/app.py"), ("café.py", "cafe\u0301.py")])
def test_scope_permission_uses_actual_file_identity(project, declared, changed):
    a, b = project / declared, project / changed
    a.parent.mkdir(parents=True, exist_ok=True)
    a.write_text("a", encoding="utf-8")
    b.write_text("b", encoding="utf-8")
    same = a.samefile(b)
    task = Task("T-0001", "unicode", files=[declared])
    result = gates.scope_gate(task, [{"path": changed, "status": "M"}], scope_root=project)
    assert result.status == (gates.PASS if same else gates.FAIL)
    if same:
        guards.check_write(changed, project, project, [declared])
    else:
        with pytest.raises(guards.Denied):
            guards.check_write(changed, project, project, [declared])


def test_gate_does_not_guess_case_or_unicode_aliases_without_filesystem_context():
    task = Task("T-0001", "feature", files=["SRC/a.py"])
    assert gates.scope_gate(task, [{"path": "src/a.py", "status": "M"}]).status == gates.FAIL


def test_case_variant_memory_exception_needs_actual_identity(initialized):
    actual = initialized / ".agentnexus/memory"
    variant = initialized / ".AGENTNEXUS/memory"
    variant.mkdir(parents=True, exist_ok=True)
    if actual.samefile(variant):
        guards.check_write(str(variant / "note.md"), initialized, initialized, ["src"])
    else:
        with pytest.raises(guards.Denied):
            guards.check_write(str(variant / "note.md"), initialized, initialized, ["src"])


def test_backup_of_learning_only_project_restores_history(initialized, capsys):
    project = initialized
    rule_id = add_rule(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        book.disable(rule_id, "obsolete")
    before = store.journal.read_bytes()
    corrupt = store.dir / "journal.corrupt-fixture"
    corrupt.write_bytes(b"preserved interrupted tail")
    assert main(["state", "backup", "--project-dir", str(project)]) == 0
    destination = Path(capsys.readouterr().out.strip().removeprefix("backup written to "))
    assert (destination / "learning/learning.jsonl").read_bytes() == before
    assert (destination / "learning/journal.corrupt-fixture").read_bytes() == corrupt.read_bytes()
    assert not (destination / "learning/learning.lock").exists()
    records, size = state.read_journal(destination / "learning/learning.jsonl")
    book = learning.Book(records, learning.DEFAULTS, state.project_id(project), project)
    assert size == len(before) and book.get(rule_id)["status"] == learning.ARCHIVED
    assert len(book.snapshots[rule_id]) == 2


def test_learning_round_trip_keeps_decisions_history_and_existing_store_objects(initialized):
    project = initialized
    first = add_rule(project)
    store = learning.LearningStore(project)  # nesne taşıma öncesinde oluşturulmuş
    outside = store.journal
    assert move(project, "project") == 0
    assert store.journal != outside and first in store.load().rules
    with store.transaction() as book:
        book.disable(first, "retired in project location")
    second = add_rule(project, "Keep value records sorted by name")
    project_bytes = store.journal.read_bytes()
    assert move(project, "user") == 0
    assert store.journal == outside and store.journal.read_bytes() == project_bytes
    assert store.load().get(first)["status"] == learning.ARCHIVED
    assert second in store.load().rules and len(store.load().snapshots[first]) == 2
    assert list(store.dir.parent.glob("learning.before-move-*"))


def test_empty_source_does_not_resurrect_destination_learning(initialized):
    project = initialized
    add_rule(project)
    assert move(project, "project") == 0
    store = learning.LearningStore(project)
    # Kaynak günlük dışarı alınır: hedefte kalan eski kopya hiçbir zaman esas alınmamalı.
    os.replace(store.journal, store.dir / "saved-by-user")
    assert move(project, "user") == 0
    assert not learning.LearningStore(project).load().rules


def test_failed_relocation_leaves_source_active_and_readable(initialized, monkeypatch):
    project = initialized
    rule_id = add_rule(project)
    source = state.state_dir(project)
    original = (project / ".agentnexus/config.json").read_bytes()
    from agentnexus import cli_state
    write = cli_state.atomic_write_text
    def fail_publish(path, text):
        if path.name == "config.json":
            raise OSError("simulated publication failure")
        return write(path, text)
    monkeypatch.setattr(cli_state, "atomic_write_text", fail_publish)
    with pytest.raises(OSError):
        move(project, "project")
    assert state.state_dir(project) == source
    assert (project / ".agentnexus/config.json").read_bytes() == original
    assert rule_id in learning.LearningStore(project).load().rules


def test_relocation_refuses_active_tasks(initialized):
    project = initialized
    store = TaskStore(project)
    with store.transaction() as board:
        task, _ = board.add("active", now=now_utc())
        board.start(task.id, session="live", now=now_utc())
    before = state.state_dir(project)
    assert move(project, "project") == 1
    assert state.state_dir(project) == before and store.load().get(task.id).state == "running"


@pytest.mark.parametrize("variable,value", [(state.LOCATION_ENV, "user"), (state.STATE_DIR_ENV, "explicit")])
def test_relocation_refuses_environment_overrides(initialized, monkeypatch, variable, value):
    if variable == state.STATE_DIR_ENV:
        value = str(initialized.parent / "explicit")
    monkeypatch.setenv(variable, value)
    before = (initialized / ".agentnexus/config.json").read_bytes()
    assert move(initialized, "project") == 1
    assert (initialized / ".agentnexus/config.json").read_bytes() == before


@pytest.mark.parametrize("kind", ["learning", "task"])
def test_writer_waits_for_relocation_and_uses_new_location(initialized, monkeypatch, kind):
    project = initialized
    add_rule(project)
    ready, done = threading.Event(), threading.Event()
    errors = []
    stale_store = learning.LearningStore(project)
    from agentnexus import cli_state
    publish = cli_state.atomic_write_text
    def writer():
        ready.set()
        try:
            if kind == "learning":
                with stale_store.transaction() as book:
                    book.propose(text="Keep value records sorted by name", kind="convention", source="user",
                                 files=["value.py"], roles=[], evidence={"kind": "user-terminal"}, root=project)
            else:
                with TaskStore(project).transaction() as board:
                    board.add("after move", now=now_utc())
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()
    threads = []
    def interleaved(path, text):
        if path.name == "config.json":
            thread = threading.Thread(target=writer)
            threads.append(thread)
            thread.start()
            assert ready.wait(2)
            assert not done.wait(0.15), "writer entered an incomplete relocation"
        return publish(path, text)
    monkeypatch.setattr(cli_state, "atomic_write_text", interleaved)
    try:
        assert move(project, "project") == 0
    finally:
        for thread in threads:
            thread.join(timeout=5)
    assert done.is_set() and not errors
    assert len(learning.LearningStore(project).load().rules) == (2 if kind == "learning" else 1)
    assert len(TaskStore(project).load().tasks) == (1 if kind == "task" else 0)


def test_copy_failure_keeps_source_and_previous_destination_learning(initialized, monkeypatch):
    import shutil
    project = initialized
    rule_id = add_rule(project)
    source = state.state_dir(project)
    assert move(project, "project") == 0
    add_rule(project, "Keep value records sorted by name")
    previous_target = (source / "learning/learning.jsonl").read_bytes()
    def fail_copy(*args):
        raise OSError("simulated copy failure")
    monkeypatch.setattr(shutil, "copyfileobj", fail_copy)
    with pytest.raises(OSError):
        move(project, "user")
    assert state.location(project) == "project"
    assert (source / "learning/learning.jsonl").read_bytes() == previous_target
    assert rule_id in learning.LearningStore(project).load().rules


def test_backup_waits_for_learning_writer_and_copies_complete_journal(initialized):
    project = initialized
    store = learning.LearningStore(project)
    started, done = threading.Event(), threading.Event()
    results, errors = [], []
    def backup():
        started.set()
        try:
            results.append(state.backup(project))
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()
    with store.transaction() as book:
        book.propose(text="Keep values as integer cents", kind="convention", source="user", files=["value.py"],
                     roles=[], evidence={"kind": "user-terminal"}, root=project)
        thread = threading.Thread(target=backup)
        thread.start()
        assert started.wait(2) and not done.wait(0.15)
    thread.join(timeout=5)
    assert done.is_set() and not errors
    assert (results[0] / "learning/learning.jsonl").read_bytes() == store.journal.read_bytes()


def test_backup_preserves_legacy_task_state_before_first_runtime_write(initialized):
    board = Board()
    board.add("legacy", now=now_utc())
    (initialized / ".agentnexus/tasks.json").write_text(board.to_json(), encoding="utf-8")
    backup = state.backup(initialized)
    assert (backup / "tasks.json").is_file()
    assert (backup / "journal.jsonl").is_file()
    assert [task.title for task in TaskStore(initialized).load().tasks.values()] == ["legacy"]


def test_relocation_preserves_private_state_file_modes(initialized):
    store = TaskStore(initialized)
    with store.transaction() as board:
        board.add("private task state", now=now_utc())
    add_rule(initialized)
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert move(initialized, "project") == 0
    assert stat.S_IMODE(store.path.stat().st_mode) == mode
