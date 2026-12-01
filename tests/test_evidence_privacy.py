"""Devir denetimi: gizlilik ve test kanıtının içerik/tur bağı için regresyonlar."""

from __future__ import annotations

import json
import os
import sys

import pytest

from agentnexus import cli_flow, fingerprint, gates, learning
from agentnexus.memory import init_project
from agentnexus.settings import validate_settings
from agentnexus.tasks import Task, TaskError, TaskStore, now_utc
from agentnexus.verify import run_verification

KEY = "sk-" + "a1B2c3D4" * 4  # yalnız sahte test verisi
COMMAND = [sys.executable, "-c", "print('ok')"]


@pytest.fixture
def running(project):
    init_project(project)
    (project / "value.txt").write_text("GOOD", encoding="utf-8")
    store = TaskStore(project)
    with store.transaction() as board:
        task, _ = board.add("check value", files=["value.txt"], agent="developer", now=now_utc())
        board.start(task.id, session="audit", now=now_utc())
    return store, task.id


@pytest.mark.parametrize("length", [399, 400, 401, 1600, 1700])
@pytest.mark.parametrize("position", ["first", "last"])
def test_learning_never_stores_a_secret_at_text_length_boundaries(project, length, position):
    init_project(project)
    text = (KEY + " " + "x" * (length - len(KEY) - 1) if position == "first"
            else "x" * (length - len(KEY) - 1) + " " + KEY)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        outcome = book.propose(text=text, kind="pitfall", source="agent", files=["value.txt"], roles=[],
                               evidence={"kind": "agent-note", "task": "T-0001"}, root=project)
    assert outcome["result"] == "rejected"
    assert KEY not in json.dumps(outcome)
    assert not store.load().rules and len(store.load().rejected) == 1
    assert KEY not in store.journal.read_text(encoding="utf-8")


def test_oversized_benign_input_is_not_archived_as_an_unbounded_rule(project):
    init_project(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        result = book.propose(text="x" * 10000, kind="convention", source="agent", files=[], roles=[],
                              evidence={"kind": "agent-note"}, root=project)
    assert result["result"] == "rejected" and not store.load().rules
    assert store.journal.stat().st_size < 1500


@pytest.mark.parametrize("operation", ["reject", "disable"])
@pytest.mark.parametrize("reason", ["password=" + KEY, KEY + " " + "\ufb03" * 130])
def test_learning_user_reason_does_not_persist_credentials(project, operation, reason):
    init_project(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        rule = book.propose(text="Keep values as integer cents", kind="convention", source="user",
                            files=["value.txt"], roles=[], evidence={"kind": "user-terminal"}, root=project)["rule"]
        getattr(book, operation)(rule["id"], reason)
    assert KEY not in store.journal.read_text(encoding="utf-8")


def test_failure_ids_are_redacted_before_journal_memory_and_packet(running, project, monkeypatch):
    store, task_id = running
    command = [sys.executable, "-c", "import os; print('FAILED tests/test_x.py::test_key[' + os.environ['FAKE_KEY'] + ']'); raise SystemExit(1)"]
    monkeypatch.setenv("FAKE_KEY", KEY)
    task, entry = cli_flow.run_task_tests(project, store, task_id, "audit", command, 10,
                                         validate_settings({}))
    assert KEY not in json.dumps(entry)
    assert "REDACTED" in str(entry["failing"])
    cli_flow.write_task_packet(project, task, validate_settings({}))
    for directory in (store.dir, project / ".agentnexus"):
        for path in directory.rglob("*"):
            if path.is_file():
                assert KEY not in path.read_text(encoding="utf-8", errors="replace"), path


def test_private_key_header_outside_tail_does_not_leave_key_body(project, monkeypatch):
    body = "Q" * 200
    monkeypatch.setenv("FAKE_PEM", "-----BEGIN PRIVATE KEY-----\n" + (body + "\n") * 25 + "-----END PRIVATE KEY-----")
    evidence = run_verification([sys.executable, "-c", "import os; print(os.environ['FAKE_PEM'])"], project, 10)
    assert body not in evidence["tail"] and "REDACTED" in evidence["tail"]


def test_shared_test_cannot_certify_content_it_wrote_after_checking(running, project):
    store, task_id = running
    command = [sys.executable, "-c", "from pathlib import Path; p=Path('value.txt'); assert p.read_text()=='GOOD'; p.write_text('BAD')"]
    settings = validate_settings({"quality_gates": {"test_command": command}})
    task, evidence = cli_flow.run_task_tests(project, store, task_id, "audit", command, 10, settings)
    assert evidence["exit_code"] == 0  # çıkış kodu doğru kalır, kapı içeriği reddeder
    current = cli_flow.fingerprint(project, task)
    assert next(g for g in gates.evaluate(task, settings, current) if g.gate == "tests").status == gates.FAIL
    assert cli_flow._reusable_pass(task, settings, current) is None
    with pytest.raises(TaskError):
        with store.transaction() as board:
            board.complete(task_id, settings, session="audit", now=now_utc(), fingerprint=current)


def test_unchanged_shared_content_still_reuses_a_passing_run(running, project):
    store, task_id = running
    settings = validate_settings({"quality_gates": {"test_command": COMMAND}})
    task, evidence = cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, settings)
    assert cli_flow._reusable_pass(task, settings, cli_flow.fingerprint(project, task)) == evidence
    code, _, _ = cli_flow.finish_one(project, store, task_id, "audit", settings, run_tests=True, timeout=10)
    assert code == 0
    assert len([e for e in store.load().get(task_id).evidence if e["kind"] == "test"]) == 1


def test_missing_worktree_never_falls_back_to_testing_other_content(running, project):
    store, task_id = running
    with store.transaction() as board:
        board.set_workspace(task_id, {"mode": "worktree", "path": str(project / "gone"), "tree": "old-tree"}, now_utc())
    with pytest.raises(TaskError, match="workspace is unavailable"):
        cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, validate_settings({}))
    assert not store.load().get(task_id).evidence


def test_missing_worktree_cannot_complete_using_a_cached_passing_fingerprint(running, project):
    store, task_id = running
    settings = validate_settings({"quality_gates": {"test_command": COMMAND}})
    _, evidence = cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, settings)
    with store.transaction() as board:
        board.set_workspace(task_id, {"mode": "worktree", "path": str(project / "gone"),
                                     "tree": evidence["fingerprint"]}, now_utc())
    code, _, result = cli_flow.finish_one(project, store, task_id, "audit", settings, run_tests=True, timeout=10)
    assert code != 0 and not result["completed"]
    assert store.load().get(task_id).state != "completed"


def test_normalized_oversized_secret_text_is_not_saved(project):
    init_project(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        book.propose(text=KEY + " " + "\ufb03" * 130, kind="pitfall", source="agent", files=[], roles=[],
                     evidence={"kind": "agent-note"}, root=project)
    assert not store.load().rules and KEY not in store.journal.read_text(encoding="utf-8")


def test_benign_rule_at_maximum_length_is_still_supported(project):
    init_project(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        result = book.propose(text="Keep values sorted " + "x" * (learning.MAX_TEXT - 19), kind="convention",
                              source="user", files=["value.txt"], roles=[], evidence={"kind": "user-terminal"}, root=project)
    assert result["result"] == "recorded" and len(result["rule"]["text"]) == learning.MAX_TEXT


def test_io_error_invalidates_previously_passing_evidence(running, project, monkeypatch):
    store, task_id = running
    settings = validate_settings({})
    task, _ = cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, settings)
    def unreadable(*args):
        raise OSError("simulated unreadable file")
    monkeypatch.setattr(fingerprint, "_file_digest", unreadable)
    assert cli_flow.fingerprint(project, task) is None
    assert next(g for g in gates.evaluate(task, settings, None) if g.gate == "tests").status == gates.FAIL


@pytest.mark.parametrize("change", ["round", "session", "claim", "scope", "workspace"])
def test_result_is_not_recorded_if_execution_identity_changed(running, project, monkeypatch, change):
    store, task_id = running
    execute = cli_flow.run_verification
    def interleaved(*args, **kwargs):
        evidence = execute(*args, **kwargs)
        with store.transaction() as board:
            task = board.get(task_id)
            if change == "round":
                board.record_review(task_id, reviewer="reviewer", verdict="changes-requested", summary="retry",
                                    session="audit", now=now_utc())
            elif change == "session":
                task.session = "someone-else"
            elif change == "claim":
                board.claim(task_id, agent_id="another-writer", agent_type="nexus-developer",
                            session="audit", now=now_utc())
            elif change == "scope":
                board.add_scope(task_id, ["another.txt"], now_utc(), session="audit")
            else:
                board.set_workspace(task_id, {"mode": "shared", "reason": "changed"}, now_utc())
        return evidence
    monkeypatch.setattr(cli_flow, "run_verification", interleaved)
    with pytest.raises(TaskError):
        cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, validate_settings({}))
    assert not any(e["kind"] == "test" for e in store.load().get(task_id).evidence)


@pytest.mark.parametrize("missing", ["current", "recorded", "both"])
@pytest.mark.parametrize("gate_name", ["tests", "review", "approval"])
def test_required_evidence_fails_closed_without_a_fingerprint(missing, gate_name):
    task = Task("T-0001", "feature", agent="developer", priority="critical")
    common = {"id": "E-1", "at": "2026-11-30T00:00:00+00:00", "epoch": 0,
              "fingerprint": "content" if missing == "current" else None}
    task.evidence = [dict(common, kind="test", source="executed", exit_code=0, command=["pytest"]),
                     dict(common, kind="review", reviewer="user", verdict="approve", verification_source="interactive-tty")]
    current = "content" if missing == "recorded" else None
    gate = next(g for g in gates.evaluate(task, validate_settings({}), current) if g.gate == gate_name)
    assert gate.status == gates.FAIL and "fingerprint" in gate.detail


@pytest.mark.parametrize("limit", ["MAX_FILES", "MAX_BYTES"])
def test_unavailable_shared_fingerprint_blocks_completion(running, project, monkeypatch, limit):
    store, task_id = running
    settings = validate_settings({})
    cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, settings)
    monkeypatch.setattr(fingerprint, limit, 0)
    task = store.load().get(task_id)
    assert cli_flow.fingerprint(project, task) is None
    code, _, _ = cli_flow.finish_one(project, store, task_id, "audit", settings, run_tests=False, timeout=10)
    assert code == 3 and store.load().get(task_id).state != "completed"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs Windows privileges")
@pytest.mark.parametrize("scope", ["link", "link/value.txt", "src"])
def test_fingerprint_refuses_links_in_scope_instead_of_certifying_untracked_targets(project, scope):
    outside = project.parent / "outside"
    outside.mkdir()
    (outside / "value.txt").write_text("one", encoding="utf-8")
    (project / "link").symlink_to(outside, target_is_directory=True)
    (project / "src").mkdir()
    (project / "src/linked.txt").symlink_to(outside / "value.txt")
    assert fingerprint.scope_fingerprint(project, [scope]) is None


def test_shared_completion_rechecks_content_under_the_task_transaction(running, project, monkeypatch):
    store, task_id = running
    settings = validate_settings({})
    cli_flow.run_task_tests(project, store, task_id, "audit", COMMAND, 10, settings)
    evaluate = gates.evaluate
    calls = []
    def interleaved(*args, **kwargs):
        result = evaluate(*args, **kwargs)
        if not calls:
            (project / "value.txt").write_text("BAD", encoding="utf-8")
        calls.append(True)
        return result
    monkeypatch.setattr(gates, "evaluate", interleaved)
    with pytest.raises(TaskError):
        cli_flow.finish_one(project, store, task_id, "audit", settings, run_tests=False, timeout=10)
    assert store.load().get(task_id).state != "completed"


@pytest.mark.parametrize("invalid", ["different-command", "later-failure", "reported", "changed-content", "stale-green"])
def test_learning_does_not_invent_red_green_evidence(project, invalid):
    init_project(project)
    store = learning.LearningStore(project)
    with store.transaction() as book:
        book.propose(text="Keep values as integer cents", kind="convention", source="agent", files=["value.txt"],
                     roles=[], evidence={"kind": "agent-note", "task": "T-0001"}, root=project)
    red = {"id": "E-1", "kind": "test", "source": "executed", "exit_code": 1, "command": ["pytest"],
           "at": "2026-11-30T00:00:00+00:00", "epoch": 0, "failing": ["tests/test_value.py::test_x"]}
    green = {**red, "id": "E-2", "exit_code": 0, "at": "2026-11-30T00:01:00+00:00", "fingerprint": "content"}
    if invalid == "different-command":
        red["command"] = ["unittest"]
    elif invalid == "later-failure":
        red["at"] = "2026-11-30T00:02:00+00:00"
    elif invalid == "reported":
        red["source"] = "reported"
    elif invalid == "changed-content":
        green["fingerprint"] = "changed-during-test:time"
    else:
        green["epoch"] = 1
    task = Task("T-0001", "feature", state="completed", agent="developer", files=["value.txt"], evidence=[red, green])
    learning.harvest(project, task, type("BoardFixture", (), {"tasks": {task.id: task}})(), validate_settings({}))
    rule, = store.load().rules.values()
    assert "red-green" not in {e["kind"] for e in rule["evidence"]}
    assert rule["status"] == learning.CANDIDATE
