"""O01/O02: bağımsız karar kanıtı ve iç içe proje sınırları."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from agentnexus import gates, metrics, state
from agentnexus.approvals import verify_task_approvals, find_issuer
from agentnexus.cli import main
from agentnexus.guards import Denied, check_bash, check_write
from agentnexus.settings import validate_settings
from agentnexus.tasks import Board
from test_approvals import SESSION, write_transcript

NOW = datetime.now(timezone.utc)


def review_task():
    board = Board()
    task, _ = board.add("review me", agent="developer", priority="high", requires_tests=False, now=NOW)
    board.start(task.id, session=SESSION, now=NOW)
    board.record_review(task.id, reviewer="reviewer", verdict="approve", summary="reported", now=NOW,
                        session=SESSION, fingerprint="content-v1")
    return task


def review_gate(task):
    return next(g for g in gates.evaluate(task, validate_settings({}), fingerprint="content-v1")
                if g.gate == "review")


def report(home, project, task, *, role="nexus-reviewer", changes=None, cwd=None,
           session=SESSION, when=NOW, text=None, agent_id="review1"):
    payload = {"project_id": state.project_id(project), "task_id": task.id,
               "epoch": task.epoch, "fingerprint": "content-v1", "verdict": "approve"}
    payload.update(changes or {})
    path = home / ".claude/projects/-proj" / session / "subagents" / f"agent-{agent_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix(".meta.json").write_text(json.dumps({"agentType": role}), encoding="utf-8")
    item = {"type": "assistant", "sessionId": session, "cwd": str(cwd or project),
            "timestamp": when.isoformat(), "message": {"id": "msg-review", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": text if text is not None else
                         "VERDICT: approve\nNo findings.\nAGENTNEXUS_REVIEW " + json.dumps(payload)}]}}
    path.write_text(json.dumps(item) + "\n", encoding="utf-8")
    return path


def test_reported_review_without_identity_fails():
    task = review_task()
    assert review_gate(task).status == gates.FAIL


def test_relay_command_alone_is_not_a_reviewer_decision(project, isolated_home):
    task = review_task()
    write_transcript(isolated_home, project, when=NOW,
                     command="agentnexus task review T-0001 --reviewer reviewer --verdict approve")
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


def test_read_only_reviewer_report_authenticates_without_bash(project, isolated_home):
    task = review_task()
    report(isolated_home, project, task)
    assert verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW) == 1
    assert review_gate(task).status == gates.PASS
    assert task.evidence[-1]["review_agent_type"] == "nexus-reviewer"
    assert verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW) == 0


@pytest.mark.parametrize("changes", [{"project_id": "other"}, {"task_id": "T-0002"}, {"epoch": 0},
                                     {"fingerprint": "old"}, {"verdict": "changes-requested"}])
def test_review_report_must_bind_project_task_round_content_and_verdict(project, isolated_home, changes):
    task = review_task()
    report(isolated_home, project, task, changes=changes)
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


@pytest.mark.parametrize("role", ["nexus-developer", "nexus-orchestrator", "unknown", "nexus-security"])
def test_report_identity_must_match_the_named_independent_reviewer(project, isolated_home, role):
    task = review_task()
    report(isolated_home, project, task, role=role)
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


@pytest.mark.parametrize("option", ["old", "future", "other-session", "contradiction", "quoted"])
def test_unrelated_or_nonfinal_text_cannot_approve(project, isolated_home, option):
    task = review_task()
    opts = {"old": {"when": NOW - timedelta(hours=1)}, "future": {"when": NOW + timedelta(minutes=1)},
            "other-session": {"session": "bbbbbbbb-1111-2222-3333-444444444444"},
            "contradiction": {"text": "VERDICT: changes-requested\nAGENTNEXUS_REVIEW " + json.dumps({
                "project_id": state.project_id(project), "task_id": task.id, "epoch": task.epoch,
                "fingerprint": "content-v1", "verdict": "approve"})},
            "quoted": {"text": "Example only:\nVERDICT: approve\n"}}
    report(isolated_home, project, task, **opts[option])
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


@pytest.fixture
def nested(project):
    assert main(["init", "--project-dir", str(project)]) == 0
    child = project / "nested"
    child.mkdir()
    assert main(["init", "--project-dir", str(child)]) == 0
    return project, child


@pytest.mark.parametrize("command", ["agentnexus task list --project-dir nested",
                                    "agentnexus task list --project-dir=nested",
                                    "cd nested && agentnexus task list",
                                    "cd nested && cd .. && agentnexus task list"])
def test_writer_cannot_select_nested_independent_project(nested, command):
    root, _ = nested
    with pytest.raises(Denied):
        check_bash("developer", command, cwd=root, project_root=root)


def test_write_scope_cannot_grant_another_initialized_project(nested):
    root, child = nested
    with pytest.raises(Denied):
        check_write(str(child / "app.py"), root, root, [""])


@pytest.mark.parametrize("role", ["developer", "orchestrator", "session"])
def test_session_override_is_not_an_agent_identity_source(nested, role):
    root, _ = nested
    with pytest.raises(Denied):
        check_bash(role, "agentnexus task list --session other-session", cwd=root, project_root=root)


def test_nested_project_transcript_cannot_supply_parent_approval_or_metrics(nested, isolated_home):
    root, child = nested
    path = write_transcript(isolated_home, child, when=NOW)
    assert find_issuer(SESSION, isolated_home / ".claude/projects", root, "T-0001", "approve", NOW.isoformat()) is None
    assert metrics.import_transcript(root, path, agent_type="nexus-orchestrator", agent_id="a", session=SESSION) is None


def test_nested_reviewer_report_cannot_approve_parent(nested, isolated_home):
    root, child = nested
    task = review_task()
    report(isolated_home, root, task, cwd=child)
    verify_task_approvals(task, root, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


@pytest.mark.parametrize("override", ["--project-dir other", "--session other-session"])
def test_transcript_command_override_cannot_supply_this_projects_approval(nested, isolated_home, override):
    root, _ = nested
    write_transcript(isolated_home, root, when=NOW,
                     command="agentnexus task review T-0001 --reviewer orchestrator --verdict approve " + override)
    assert find_issuer(SESSION, isolated_home / ".claude/projects", root, "T-0001", "approve", NOW.isoformat()) is None


def test_review_report_cannot_be_replayed_for_a_second_record(project, isolated_home):
    task = review_task()
    task.evidence.append(dict(task.evidence[-1], id="E-2"))
    report(isolated_home, project, task)
    assert verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW) == 1
    assert task.evidence[0].get("review_report_id")
    assert not task.evidence[1].get("review_report_id")
    assert review_gate(task).status == gates.FAIL


def test_an_intermediate_approval_followed_by_another_response_cannot_approve(project, isolated_home):
    task = review_task()
    path = report(isolated_home, project, task)
    message = json.loads(path.read_text())
    message["message"]["content"] = [{"type": "text", "text": "VERDICT: changes-requested\nBug found."}]
    with path.open("a") as handle:
        handle.write(json.dumps(message) + "\n")
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


@pytest.mark.parametrize("role", ["developer", "orchestrator", "session"])
def test_nested_cwd_cannot_be_attributed_to_parent(nested, role):
    root, child = nested
    with pytest.raises(Denied):
        check_bash(role, "agentnexus task list", cwd=child, project_root=root)


def test_real_subdirectories_and_task_worktrees_stay_in_the_same_project(nested, isolated_home):
    root, _ = nested
    from agentnexus.detect import belongs_to_project
    sub = root / "src"
    sub.mkdir()
    worktree = root / ".agentnexus/worktrees/T-0001/src"
    worktree.mkdir(parents=True)
    for cwd in (root, sub, worktree):
        assert belongs_to_project(cwd, root)
        check_bash("developer", "agentnexus task list", cwd=cwd, project_root=root)
        check_bash("orchestrator", "agentnexus task list", cwd=cwd, project_root=root)
        check_write(str(cwd / "app.py"), cwd, root, [""],
                    workspace_root=worktree.parent if cwd == worktree else None)
    path = write_transcript(isolated_home, worktree, when=NOW)
    assert find_issuer(SESSION, isolated_home / ".claude/projects", root, "T-0001", "approve", NOW.isoformat())
    assert metrics.import_transcript(root, path, agent_type="nexus-orchestrator", agent_id="a", session=SESSION)


def test_cli_unverified_review_fails_then_real_report_passes(project, isolated_home, monkeypatch, capsys):
    from agentnexus.tasks import TaskStore
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    def cli(*args):
        return main([*args, "--project-dir", str(project)])
    assert cli("init") == 0
    assert cli("task", "add", "review", "--agent", "developer", "--priority", "high", "--no-tests") == 0
    assert cli("task", "start", "T-0001") == 0
    assert cli("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve") == 0
    assert cli("task", "complete", "T-0001") == 3
    task = TaskStore(project).load().get("T-0001")
    report(isolated_home, project, task, changes={"fingerprint": task.evidence[-1]["fingerprint"]},
           when=datetime.fromisoformat(task.evidence[-1]["at"]))
    assert cli("task", "verify-approval", "T-0001") == 0
    assert TaskStore(project).load().get("T-0001").evidence[-1].get("review_report_id")
    assert cli("task", "complete", "T-0001") == 0


def test_security_agent_can_supply_its_own_authenticated_verdict(project, isolated_home):
    task = review_task()
    task.evidence[-1]["reviewer"] = "security"
    report(isolated_home, project, task, role="nexus-security")
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.PASS


@pytest.mark.parametrize("damage", ["metadata", "session", "model", "bool-epoch", "tool-use"])
def test_missing_identity_or_malformed_report_never_approves(project, isolated_home, damage):
    task = review_task()
    path = report(isolated_home, project, task, changes={"epoch": True} if damage == "bool-epoch" else {})
    item = json.loads(path.read_text())
    if damage == "metadata":
        path.with_suffix(".meta.json").unlink()
    elif damage == "session":
        item["sessionId"] = "another-session"
    elif damage == "model":
        item["message"]["model"] = "<synthetic>"
    elif damage == "tool-use":
        item["message"]["content"].append({"type": "tool_use", "name": "Read", "input": {}})
    path.write_text(json.dumps(item) + "\n")
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


def test_persisted_review_proof_cannot_be_copied_to_another_project(nested, isolated_home):
    root, child = nested
    task = review_task()
    report(isolated_home, root, task)
    verify_task_approvals(task, root, isolated_home / ".claude/projects", NOW)
    assert next(g for g in gates.evaluate(task, validate_settings({}), "content-v1", scope_root=root)
                if g.gate == "review").status == gates.PASS
    assert next(g for g in gates.evaluate(task, validate_settings({}), "content-v1", scope_root=child)
                if g.gate == "review").status == gates.FAIL


def test_unverified_approval_cannot_clear_an_earlier_objection(project, isolated_home):
    task = review_task()
    task.evidence[0]["verdict"] = "changes-requested"
    task.evidence.append(dict(task.evidence[0], id="E-2", verdict="approve"))
    task.evidence.append(dict(task.evidence[0], id="E-3", reviewer="security", verdict="approve"))
    report(isolated_home, project, task, role="nexus-security")
    verify_task_approvals(task, project, isolated_home / ".claude/projects", NOW)
    assert review_gate(task).status == gates.FAIL


def test_cd_into_another_project_cannot_supply_approval(nested, isolated_home):
    root, _ = nested
    write_transcript(isolated_home, root, when=NOW,
                     command="cd nested && agentnexus task review T-0001 --reviewer orchestrator --verdict approve")
    assert find_issuer(SESSION, isolated_home / ".claude/projects", root, "T-0001", "approve", NOW.isoformat()) is None


def test_nested_project_task_and_learning_journals_remain_separate(nested):
    from agentnexus.tasks import TaskStore
    from agentnexus.learning import LearningStore
    root, child = nested
    for project, title in ((root, "outer task"), (child, "inner task")):
        with TaskStore(project).transaction() as board:
            board.add(title, now=NOW)
        with LearningStore(project).transaction() as book:
            result = book.propose(text=title, kind="solution", source="user", files=["src"], roles=[],
                                  evidence={}, root=project)
            assert result["result"] == "recorded"
    assert state.state_dir(root) != state.state_dir(child)
    assert TaskStore(root).load().get("T-0001").title == "outer task"
    assert TaskStore(child).load().get("T-0001").title == "inner task"
    assert {r["text"] for r in LearningStore(root).load().rules.values()} == {"outer task"}
    assert {r["text"] for r in LearningStore(child).load().rules.values()} == {"inner task"}
