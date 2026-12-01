"""`agentnexus task` CLI ve gerçek doğrulama komutu (uçtan uca, alt süreçle)."""

from conftest import state_file
import json
import sys

import pytest

from agentnexus.cli import main
from agentnexus.cli_tasks import (
    EXIT_CONFLICT, EXIT_GATE, EXIT_LIMIT, EXIT_OK, EXIT_TESTS_FAILED,
)
from agentnexus.metrics import load_events
from agentnexus.verify import parse_failures

PY = sys.executable
PASS_CMD = [PY, "-c", "print('1 passed')"]
FAIL_CMD = [PY, "-c", "import sys; print('FAILED tests/test_a.py::test_x - boom'); sys.exit(1)"]


@pytest.fixture
def proj(project, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "sess-1")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    assert main(["init", "--project-dir", str(project)]) == 0
    return project


def task(proj, sub, *args):
    # Seçenekler `--` ayracından önce gelmeli; sonrası doğrulama komutudur.
    return main(["task", sub, "--project-dir", str(proj), *[str(a) for a in args]])


def task_json(proj, capsys, sub, *args):
    capsys.readouterr()
    code = main(["task", sub, "--project-dir", str(proj), "--json", *[str(a) for a in args]])
    return code, json.loads(capsys.readouterr().out)


def test_task_commands_require_init(project, capsys):
    assert main(["task", "add", "x", "--project-dir", str(project)]) == 1
    assert "agentnexus init" in capsys.readouterr().err


def test_add_list_show_next_graph(proj, capsys):
    assert task(proj, "add", "models", "--agent", "developer", "--files", "src/models") == 0
    assert task(proj, "add", "api", "--agent", "developer", "--files", "src/api", "--depends", "T-0001") == 0
    code, data = task_json(proj, capsys, "list")
    assert [t["id"] for t in data["tasks"]] == ["T-0001", "T-0002"]
    code, data = task_json(proj, capsys, "next", "--parallel")
    assert [t["id"] for t in data["tasks"]] == ["T-0001"]
    code, data = task_json(proj, capsys, "graph")
    assert data["waves"] == [["T-0001"], ["T-0002"]]
    code, data = task_json(proj, capsys, "show", "T-0002")
    assert data["depends_on"] == ["T-0001"] and data["state"] == "pending"
    board_md = (proj / ".agentnexus" / "memory" / "task-board.md").read_text(encoding="utf-8")
    assert "T-0002" in board_md and "Do not edit" in board_md


def test_duplicate_key_is_idempotent(proj, capsys):
    code, first = task_json(proj, capsys, "add", "x", "--key", "plan:x")
    code, second = task_json(proj, capsys, "add", "x", "--key", "plan:x")
    assert first["created"] and not second["created"]
    assert first["task"]["id"] == second["task"]["id"]


def test_conflicting_start_exit_code(proj, capsys):
    task(proj, "add", "a", "--files", "src")
    task(proj, "add", "b", "--files", "src/x.py")
    assert task(proj, "start", "T-0001") == EXIT_OK
    assert task(proj, "start", "T-0002", "--session", "other") == EXIT_CONFLICT
    assert "conflict" in capsys.readouterr().out


def test_full_cli_flow_with_real_verification(proj, capsys, isolated_home, monkeypatch):
    from test_approvals import SESSION, write_review_report
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    task(proj, "add", "feature", "--agent", "developer", "--priority", "high", "--files", "src")
    assert task(proj, "start", "T-0001") == 0
    assert task(proj, "complete", "T-0001") == EXIT_GATE

    capsys.readouterr()
    assert task(proj, "verify", "T-0001", "--", *FAIL_CMD) == EXIT_TESTS_FAILED
    assert "tests/test_a.py::test_x" in capsys.readouterr().out
    assert task(proj, "attempt", "T-0001", "--agent", "debugger", "--note", "fix boom") == 0
    assert task(proj, "verify", "T-0001", "--", *PASS_CMD) == EXIT_OK
    assert task(proj, "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve") == 0
    write_review_report(isolated_home, proj)
    assert task(proj, "finding", "T-0001", "--severity", "critical", "--summary", "secret logged") == 0
    code, data = task_json(proj, capsys, "gates", "T-0001")
    assert code == EXIT_GATE and not data["passed"]
    assert task(proj, "resolve", "T-0001", "F-1", "--note", "removed log line") == 0
    code, data = task_json(proj, capsys, "complete", "T-0001")
    assert code == 0 and data["completed"]

    code, data = task_json(proj, capsys, "show", "T-0001")
    tests = [e for e in data["evidence"] if e["kind"] == "test"]
    assert [e["exit_code"] for e in tests] == [1, 0]
    assert all(e["source"] == "executed" and e["duration_s"] >= 0 for e in tests)
    assert tests[0]["failing"] == ["tests/test_a.py::test_x"]
    events, bad = load_events(proj)
    kinds = [e["event"] for e in events]
    assert bad == 0 and kinds.count("verification") == 2 and "task_completed" in kinds


def test_self_healing_limit_via_cli(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["self_healing"] = {"max_attempts": 2}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    task(proj, "add", "a", "--files", "src")
    task(proj, "add", "b", "--depends", "T-0001")
    task(proj, "start", "T-0001")
    assert task(proj, "verify", "T-0001", "--", *FAIL_CMD) == EXIT_TESTS_FAILED
    for _ in range(2):
        assert task(proj, "attempt", "T-0001", "--agent", "debugger") == 0
        code = task(proj, "verify", "T-0001", "--", *FAIL_CMD)
    assert code == EXIT_LIMIT
    code, data = task_json(proj, capsys, "show", "T-0001")
    assert data["state"] == "failed"
    code, data = task_json(proj, capsys, "show", "T-0002")
    assert data["state"] == "blocked"
    assert task(proj, "attempt", "T-0001") == EXIT_LIMIT


def test_verify_refuses_inactive_task_and_missing_command(proj, capsys):
    task(proj, "add", "a")
    assert task(proj, "verify", "T-0001", "--", *PASS_CMD) == 1
    task(proj, "start", "T-0001")
    assert task(proj, "verify", "T-0001", "--", "definitely-not-a-command-xyz") == 1
    assert task(proj, "verify", "T-0001") == 1
    code, data = task_json(proj, capsys, "show", "T-0001")
    assert data["evidence"] == []  # çalıştırılamayan komut kanıt sayılmaz


def _age_heartbeat(proj, task_id, iso="2020-01-01T00:00:00+00:00"):
    path = state_file(proj, "tasks.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    for t in data["tasks"]:
        if t["id"] == task_id:
            t["heartbeat_at"] = iso
    path.write_text(json.dumps(data), encoding="utf-8")


def test_interruption_and_recovery_via_cli(proj, capsys):
    task(proj, "add", "done-already", "--no-tests")
    task(proj, "add", "in-progress", "--files", "src")
    task(proj, "start", "T-0001")
    task(proj, "complete", "T-0001")
    task(proj, "start", "T-0002")
    assert task(proj, "verify", "T-0002", "--", *FAIL_CMD) == EXIT_TESTS_FAILED

    # Önceki oturumun nabzı eskidi: yeni oturumda kesintiye uğramış görünür.
    _age_heartbeat(proj, "T-0002")
    code, data = task_json(proj, capsys, "recover", "--session", "sess-2")
    assert [t["id"] for t in data["interrupted"]] == ["T-0002"]
    code, data = task_json(proj, capsys, "show", "T-0002")
    assert data["state"] == "testing"  # raporlama hiçbir şey değiştirmez
    assert task(proj, "start", "T-0002", "--session", "sess-2") == 1  # çift çalıştırma koruması
    code, data = task_json(proj, capsys, "recover", "--apply", "--session", "sess-2")
    assert [t["id"] for t in data["recovered"]] == ["T-0002"]
    code, data = task_json(proj, capsys, "show", "T-0002")
    assert data["state"] == "pending" and len(data["evidence"]) == 1
    code, data = task_json(proj, capsys, "show", "T-0001")
    assert data["state"] == "completed"
    assert task(proj, "start", "T-0001", "--session", "sess-2") == 1
    assert task(proj, "start", "T-0002", "--session", "sess-2") == 0


def test_live_other_session_is_not_taken_over_without_force(proj, capsys):
    task(proj, "add", "a", "--files", "src")
    task(proj, "start", "T-0001")  # sess-1, taze nabız
    code, data = task_json(proj, capsys, "recover", "--session", "sess-2")
    assert data["interrupted"] == [] and [t["id"] for t in data["active_elsewhere"]] == ["T-0001"]
    capsys.readouterr()
    assert task(proj, "recover", "--apply", "--ids", "T-0001", "--session", "sess-2") == 1
    assert "--force" in capsys.readouterr().err
    assert task(proj, "recover", "--apply", "--ids", "T-0001", "--session", "sess-2", "--force") == 0


def test_attempt_limit_updates_board_and_metrics(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["self_healing"] = {"max_attempts": 0}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    task(proj, "add", "a")
    task(proj, "start", "T-0001")
    assert task(proj, "attempt", "T-0001") == EXIT_LIMIT
    board = (proj / ".agentnexus" / "memory" / "task-board.md").read_text(encoding="utf-8")
    assert "## failed (1)" in board
    events, _ = load_events(proj)
    assert any(e["event"] == "task_failed" for e in events)


def test_verify_uses_configured_test_command(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"test_command": PASS_CMD}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    task(proj, "add", "a")
    task(proj, "start", "T-0001")
    assert task(proj, "verify", "T-0001") == EXIT_OK
    assert task(proj, "complete", "T-0001") == EXIT_OK


def test_verify_resolves_relative_script_against_project(proj, tmp_path, monkeypatch):
    script = proj / "run-tests.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)  # sürecin cwd'si proje değil
    task(proj, "add", "a")
    task(proj, "start", "T-0001")
    assert task(proj, "verify", "T-0001", "--", PY, "run-tests.py") == EXIT_OK


def test_session_defaults_to_claude_code_env(proj, capsys, monkeypatch):
    monkeypatch.delenv("AGENTNEXUS_SESSION")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "cc-123")
    task(proj, "add", "a")
    task(proj, "start", "T-0001")
    code, data = task_json(proj, capsys, "show", "T-0001")
    assert data["session"] == "cc-123"


def test_invalid_config_section_is_an_error(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"require_tests": "no"}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    task(proj, "add", "a")
    assert task(proj, "start", "T-0001") == 1
    assert "require_tests" in capsys.readouterr().err


def test_parse_failures_formats():
    out = "\n".join([
        "FAILED tests/test_a.py::test_x - assert 1 == 2",
        "ERROR tests/test_b.py::test_y",
        "--- FAIL: TestThing (0.00s)",
        "test parser::tests::bad ... FAILED",
        "FAIL: test_z (pkg.tests.TestCase)",
        "  ✕ renders header (12 ms)",
        "PASSED tests/test_ok.py::test_ok",
    ])
    assert parse_failures(out) == [
        "tests/test_a.py::test_x", "tests/test_b.py::test_y", "TestThing",
        "parser::tests::bad", "test_z (pkg.tests.TestCase)", "renders header",
    ]


def test_verify_accepts_options_after_task_id(proj, capsys):
    """Gerçek kullanım biçimi: seçenekler kimlikten sonra, komut `--`dan sonra."""
    main(["task", "add", "a", "--project-dir", str(proj)])
    main(["task", "start", "T-0001", "--project-dir", str(proj)])
    code = main(["task", "verify", "T-0001", "--project-dir", str(proj), "--timeout", "60",
                 "--", *PASS_CMD, "--project-dir", "is-part-of-the-command"])
    assert code == EXIT_OK
    data = json.loads(state_file(proj, "tasks.json").read_text(encoding="utf-8"))
    assert data["tasks"][0]["evidence"][0]["command"][-2:] == ["--project-dir", "is-part-of-the-command"]


def test_double_dash_rejected_outside_verify(proj, capsys):
    with pytest.raises(SystemExit):
        main(["task", "list", "--project-dir", str(proj), "--", "x"])
