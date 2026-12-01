"""Görev deposu: durum makinesi, bağımlılık grafiği, çakışma, kapı, onarım, kurtarma."""

from conftest import state_file
import copy
import json
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

from agentnexus import gates
from agentnexus.memory import init_project
from agentnexus.settings import DEFAULTS, validate_settings
from agentnexus.memory import ConfigError
from agentnexus.tasks import (
    BLOCKED, COMPLETED, FAILED, PENDING, REVIEWING, RUNNING, TESTING,
    AttemptLimitError, Board, ConflictError, GateError, TaskError, TaskStore,
    normalize_scope, scopes_overlap,
)

T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
SETTINGS = copy.deepcopy(DEFAULTS)
# Saf Board testleri dosya okumaz; kanıt ve değerlendirme aynı fixture içeriğine bağlıdır.
CONTENT = "fixture-content"


def at(minutes=0):
    return T0 + timedelta(minutes=minutes)


def passing():
    return {"source": "executed", "command": ["pytest"], "exit_code": 0, "duration_s": 1.0,
            "failing": [], "tail": "", "fingerprint": CONTENT}


def failing():
    return {"source": "executed", "command": ["pytest"], "exit_code": 1, "duration_s": 1.0,
            "failing": ["t::x"], "tail": ""}


def board_with(*specs):
    b = Board()
    for spec in specs:
        title, kw = spec if isinstance(spec, tuple) else (spec, {})
        b.add(title, now=at(), **kw)
    return b


# --- temel / doğrulama -------------------------------------------------------

def test_ids_are_sequential_and_persist_round_trip():
    b = board_with("a", "b", "c")
    assert list(b.tasks) == ["T-0001", "T-0002", "T-0003"]
    again = Board.from_json(b.to_json())
    assert list(again.tasks) == list(b.tasks) and again.next_id == 4
    assert again.get("T-0002").history[0]["note"] == "created"


def test_agent_names_are_normalized_and_validated():
    b = board_with(("a", {"agent": "nexus-developer"}))
    assert b.get("T-0001").agent == "developer"
    with pytest.raises(TaskError, match="unknown agent"):
        b.add("x", now=at(), agent="hacker")


@pytest.mark.parametrize("title", ["", "  ", "a\nb", "x" * 201])
def test_invalid_titles(title):
    with pytest.raises(TaskError):
        Board().add(title, now=at())


def test_dedupe_key_prevents_duplicate_tasks():
    b = Board()
    t1, created1 = b.add("plan item", now=at(), key="plan:1")
    t2, created2 = b.add("plan item again", now=at(), key="plan:1")
    assert created1 and not created2 and t1 is t2 and len(b.tasks) == 1


def test_corrupt_or_tampered_task_file_rejected():
    with pytest.raises(TaskError):
        Board.from_json("nope")
    with pytest.raises(TaskError):
        Board.from_json(json.dumps({"schema": 99, "tasks": []}))
    b = board_with("a")
    data = json.loads(b.to_json())
    data["tasks"][0]["state"] = "done"
    with pytest.raises(TaskError, match="invalid state"):
        Board.from_json(json.dumps(data))
    data["tasks"][0]["state"] = "pending"
    data["tasks"][0]["evil"] = 1
    with pytest.raises(TaskError, match="unknown field"):
        Board.from_json(json.dumps(data))


# --- bağımlılıklar -----------------------------------------------------------

def test_unknown_dependency_rejected():
    with pytest.raises(TaskError, match="unknown task"):
        Board().add("a", now=at(), depends_on=["T-0009"])


def test_cycles_rejected_and_state_unchanged():
    b = board_with("a", ("b", {"depends_on": ["T-0001"]}), ("c", {"depends_on": ["T-0002"]}))
    with pytest.raises(TaskError, match="cycle"):
        b.set_depends("T-0001", ["T-0003"], at())
    assert b.get("T-0001").depends_on == []
    with pytest.raises(TaskError):
        b.set_depends("T-0001", ["T-0001"], at())


def test_cycle_in_file_rejected():
    b = board_with("a", ("b", {"depends_on": ["T-0001"]}))
    data = json.loads(b.to_json())
    data["tasks"][0]["depends_on"] = ["T-0002"]
    with pytest.raises(TaskError, match="cycle"):
        Board.from_json(json.dumps(data))


def test_ready_respects_dependencies_and_priority():
    b = board_with(("low", {"priority": "low"}), ("crit", {"priority": "critical"}),
                   ("child", {"depends_on": ["T-0001"]}))
    assert [t.id for t in b.ready()] == ["T-0002", "T-0001"]
    with pytest.raises(TaskError, match="waiting for"):
        b.start("T-0003", session="s", now=at())


def test_topological_order_and_dependency_unlock():
    b = board_with("a", ("b", {"depends_on": ["T-0001"], "agent": "documentation"}))
    order = [t.id for t in b.topological_order()]
    assert order.index("T-0001") < order.index("T-0002")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    b.complete("T-0001", SETTINGS, session="s", now=at(2), fingerprint=CONTENT)
    assert [t.id for t in b.ready()] == ["T-0002"]


def test_failed_dependency_blocks_and_retry_unblocks():
    b = board_with("a", ("b", {"depends_on": ["T-0001"]}))
    b.start("T-0001", session="s", now=at())
    b.fail("T-0001", reason="broken", session="s", now=at(1))
    child = b.get("T-0002")
    assert child.state == BLOCKED and "T-0001" in child.blocked_reason
    b.reopen("T-0001", reason="retry", session="s", now=at(2))
    assert child.state == PENDING and child.blocked_reason == ""


def test_manual_block_is_not_auto_unblocked():
    b = board_with("a")
    b.transition("T-0001", BLOCKED, note="waiting for API key", session=None, now=at())
    b.refresh(at(1))
    assert b.get("T-0001").state == BLOCKED


# --- durum makinesi ----------------------------------------------------------

def test_illegal_transitions_rejected():
    b = board_with("a")
    with pytest.raises(TaskError):
        b.transition("T-0001", REVIEWING, session=None, now=at())
    with pytest.raises(TaskError, match="use 'complete'"):
        b.transition("T-0001", COMPLETED, session=None, now=at())
    with pytest.raises(TaskError):
        b.transition("T-0001", "done", session=None, now=at())


def test_full_lifecycle_states(tmp_path, isolated_home):
    from test_approvals import write_review_report
    b = board_with(("a", {"priority": "high"}))
    b.start("T-0001", session="s", now=at())
    assert b.get("T-0001").state == RUNNING
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    assert b.get("T-0001").state == TESTING
    b.transition("T-0001", REVIEWING, session="s", now=at(2))
    b.record_review("T-0001", reviewer="nexus-reviewer", verdict="approve", summary="ok", now=at(3), fingerprint=CONTENT)
    write_review_report(isolated_home, tmp_path, b.get("T-0001"), authenticate=True)
    b.complete("T-0001", SETTINGS, session="s", now=at(4), fingerprint=CONTENT)
    t = b.get("T-0001")
    assert t.state == COMPLETED
    assert [h["to"] for h in t.history] == [PENDING, RUNNING, TESTING, REVIEWING, COMPLETED]


def test_completed_tasks_are_immutable():
    b = board_with(("a", {"requires_tests": False}))
    b.start("T-0001", session="s", now=at())
    b.complete("T-0001", SETTINGS, session="s", now=at(1), fingerprint=CONTENT)
    for action in (
        lambda: b.start("T-0001", session="s", now=at()),
        lambda: b.transition("T-0001", RUNNING, session="s", now=at()),
        lambda: b.record_test("T-0001", passing(), max_attempts=3, now=at()),
        lambda: b.add_finding("T-0001", severity="low", summary="x", agent=None, now=at()),
        lambda: b.fail("T-0001", reason="x", session="s", now=at()),
        lambda: b.complete("T-0001", SETTINGS, session="s", now=at(), fingerprint=CONTENT),
    ):
        with pytest.raises(TaskError):
            action()
    with pytest.raises(TaskError):
        b.reopen("T-0001", reason=" ", session="s", now=at())
    b.reopen("T-0001", reason="regression found", session="s", now=at(5))
    assert b.get("T-0001").state == PENDING


def test_start_is_idempotent_for_same_session_and_refuses_other_session():
    b = board_with("a")
    _, changed = b.start("T-0001", session="s1", now=at())
    assert changed
    _, changed = b.start("T-0001", session="s1", now=at(1))
    assert not changed
    with pytest.raises(TaskError, match="already running"):
        b.start("T-0001", session="s2", now=at(2))


# --- dosya çakışması / paralellik --------------------------------------------

@pytest.mark.parametrize("a,b,overlap", [
    ("src/api", "src/api/users.py", True),
    ("src/api", "src/apiv2", False),
    ("src/api/a.py", "src/api/a.py", True),
    ("docs", "src", False),
    ("", "src", True),
])
def test_scope_overlap(a, b, overlap):
    assert scopes_overlap(a, b) is overlap


@pytest.mark.parametrize("raw,norm", [
    ("./src/api/", "src/api"), ("src\\api\\x.py", "src/api/x.py"), ("src/**", "src"),
    ("src/*.py", "src"), (".", ""), ("**", ""), ("*", ""),
])
def test_scope_normalization(raw, norm):
    assert normalize_scope(raw) == norm


@pytest.mark.parametrize("glob", ["*.md", "**/*.py", "?x", "[ab].py"])
def test_glob_that_would_silently_mean_whole_project_is_rejected(glob):
    """İnceleme bulgusu: `*.md` kapsamı sessizce "tüm proje" oluyordu."""
    with pytest.raises(TaskError, match="cannot be reduced"):
        normalize_scope(glob)
    with pytest.raises(TaskError):
        Board().add("a", now=at(), files=[glob])


@pytest.mark.parametrize("bad", ["/etc/passwd", "../outside", "src/../../x", "C:/x"])
def test_scope_must_stay_in_project(bad):
    with pytest.raises(TaskError):
        Board().add("a", now=at(), files=[bad])


def test_start_refuses_conflicting_file_scope():
    b = board_with(("models", {"files": ["src/models"]}), ("user model", {"files": ["src/models/user.py"]}),
                   ("docs", {"files": ["docs"]}))
    b.start("T-0001", session="s1", now=at())
    with pytest.raises(ConflictError):
        b.start("T-0002", session="s2", now=at())
    b.start("T-0003", session="s3", now=at())  # ayrı dizin: izinli


def test_unscoped_writer_conflicts_with_everything_but_readers_do_not():
    b = board_with(("anything", {}), ("scoped", {"files": ["src"]}), ("audit", {"agent": "security"}))
    b.start("T-0001", session="s1", now=at())
    with pytest.raises(ConflictError):
        b.start("T-0002", session="s2", now=at())
    b.start("T-0003", session="s3", now=at())  # salt-okunur rol


def test_parallel_batch_is_conflict_free_and_respects_running():
    b = board_with(
        ("a", {"files": ["src/a"], "priority": "high"}),
        ("a2", {"files": ["src/a/x.py"]}),
        ("b", {"files": ["src/b"]}),
        ("review", {"agent": "reviewer"}),
        ("after", {"files": ["src/c"], "depends_on": ["T-0001"]}),
    )
    assert [t.id for t in b.parallel_batch()] == ["T-0001", "T-0003", "T-0004"]
    assert [t.id for t in b.parallel_batch(limit=2)] == ["T-0001", "T-0003"]
    b.start("T-0003", session="s", now=at())
    batch = [t.id for t in b.parallel_batch()]
    assert "T-0003" not in batch and "T-0001" in batch


# --- kalite kapıları ---------------------------------------------------------

def _gate(b, tid):
    return {r.gate: r.status for r in gates.evaluate(b.get(tid), SETTINGS, fingerprint=CONTENT)}


def test_tests_gate_requires_executed_passing_run():
    b = board_with(("a", {"agent": "developer"}))
    b.start("T-0001", session="s", now=at())
    assert _gate(b, "T-0001")["tests"] == gates.FAIL
    reported = passing() | {"source": "reported"}
    b.record_test("T-0001", reported, max_attempts=3, now=at(1))
    assert _gate(b, "T-0001")["tests"] == gates.FAIL
    b.record_test("T-0001", failing(), max_attempts=3, now=at(2))
    assert _gate(b, "T-0001")["tests"] == gates.FAIL
    b.record_test("T-0001", passing(), max_attempts=3, now=at(3))
    assert _gate(b, "T-0001")["tests"] == gates.PASS


def test_latest_test_run_wins():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    b.record_test("T-0001", failing(), max_attempts=3, now=at(2))
    with pytest.raises(GateError):
        b.complete("T-0001", SETTINGS, session="s", now=at(3), fingerprint=CONTENT)


def test_correction_after_passing_run_requires_new_run():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    b.attempt("T-0001", agent="debugger", note="tweak", max_attempts=3, session="s", now=at(2))
    assert _gate(b, "T-0001")["tests"] == gates.FAIL


def test_tests_not_required_for_docs_and_read_only_roles():
    b = board_with(("docs", {"agent": "documentation"}), ("audit", {"agent": "security"}),
                   ("forced", {"agent": "documentation", "requires_tests": True}))
    assert _gate(b, "T-0001")["tests"] == gates.SKIP
    assert _gate(b, "T-0002")["tests"] == gates.SKIP
    assert _gate(b, "T-0003")["tests"] == gates.FAIL


def test_significant_change_requires_independent_approval(tmp_path, isolated_home):
    from test_approvals import write_review_report
    b = board_with(("a", {"agent": "developer", "priority": "critical"}))
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    assert _gate(b, "T-0001")["review"] == gates.FAIL
    b.record_review("T-0001", reviewer="developer", verdict="approve", summary="self", now=at(2), fingerprint=CONTENT)
    assert _gate(b, "T-0001")["review"] == gates.FAIL  # bağımsız değil
    b.record_review("T-0001", reviewer="reviewer", verdict="changes-requested", summary="", now=at(3), fingerprint=CONTENT)
    assert _gate(b, "T-0001")["review"] == gates.FAIL
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=at(4), fingerprint=CONTENT)
    write_review_report(isolated_home, tmp_path, b.get("T-0001"), authenticate=True)
    assert _gate(b, "T-0001")["review"] == gates.PASS


def test_significance_flag_overrides_priority():
    b = board_with(("a", {"priority": "low", "significant": True}),
                   ("b", {"priority": "critical", "significant": False}))
    assert _gate(b, "T-0001")["review"] == gates.FAIL
    assert _gate(b, "T-0002")["review"] == gates.SKIP


def test_unresolved_critical_finding_blocks_completion():
    b = board_with(("a", {"requires_tests": False}))
    b.start("T-0001", session="s", now=at())
    b.add_finding("T-0001", severity="high", summary="meh", agent="reviewer", now=at())
    b.add_finding("T-0001", severity="critical", summary="RCE", agent="security", now=at())
    with pytest.raises(GateError) as exc:
        b.complete("T-0001", SETTINGS, session="s", now=at(1), fingerprint=CONTENT)
    assert "F-2" in str(exc.value) and "F-1" not in str(exc.value)
    with pytest.raises(TaskError):
        b.resolve_finding("T-0001", "F-2", note="", now=at())
    b.resolve_finding("T-0001", "F-2", note="patched", now=at(2))
    b.complete("T-0001", SETTINGS, session="s", now=at(3), fingerprint=CONTENT)


def test_blocking_severities_are_configurable():
    settings = validate_settings({"quality_gates": {"blocking_severities": ["high", "critical"]}})
    b = board_with(("a", {"requires_tests": False}))
    b.start("T-0001", session="s", now=at())
    b.add_finding("T-0001", severity="high", summary="x", agent=None, now=at())
    with pytest.raises(GateError):
        b.complete("T-0001", settings, session="s", now=at(1), fingerprint=CONTENT)


def test_gate_failure_leaves_task_unchanged():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    before = b.to_json()
    with pytest.raises(GateError):
        b.complete("T-0001", SETTINGS, session="s", now=at(1), fingerprint=CONTENT)
    assert b.to_json() == before


def test_settings_validation():
    with pytest.raises(ConfigError):
        validate_settings({"quality_gates": {"require_test": False}})
    with pytest.raises(ConfigError):
        validate_settings({"self_healing": {"max_attempts": "3"}})
    with pytest.raises(ConfigError):
        validate_settings({"quality_gates": {"blocking_severities": ["fatal"]}})
    assert validate_settings({"self_healing": {"max_attempts": 5}})["self_healing"]["max_attempts"] == 5


# --- kendini onarma sınırı ---------------------------------------------------

def test_attempt_limit_marks_task_failed():
    b = board_with("a", ("child", {"depends_on": ["T-0001"]}))
    b.start("T-0001", session="s", now=at())
    for n in range(3):
        b.attempt("T-0001", agent="debugger", note=f"fix {n}", max_attempts=3, session="s", now=at(n))
    with pytest.raises(AttemptLimitError):
        b.attempt("T-0001", agent="debugger", note="fix 4", max_attempts=3, session="s", now=at(4))
    assert b.get("T-0001").state == FAILED
    assert len(b.get("T-0001").attempts) == 3
    assert b.get("T-0002").state == BLOCKED
    with pytest.raises(AttemptLimitError):
        b.attempt("T-0001", agent="debugger", note="again", max_attempts=3, session="s", now=at(5))


def test_consecutive_failed_runs_are_bounded_even_without_attempt_records():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    for n in range(4):  # ilk başarısızlık + 3 düzeltme sonrası koşu
        assert b.get("T-0001").state != FAILED
        b.record_test("T-0001", failing(), max_attempts=3, now=at(n))
    assert b.get("T-0001").state == FAILED


def test_passing_run_does_not_reset_the_failure_bound():
    """v0.2.1 sıkılaştırma: araya giren geçen bir koşu (ör. `true`) başarısızlık
    sayacını sıfırlamaz; yalnız kaydedilmiş bir düzeltme denemesi sıfırlar."""
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    for n in range(3):
        b.record_test("T-0001", failing(), max_attempts=3, now=at(n))
    b.record_test("T-0001", passing(), max_attempts=3, now=at(4))
    assert b.get("T-0001").state == TESTING
    b.record_test("T-0001", failing(), max_attempts=3, now=at(5))
    assert b.get("T-0001").state == FAILED


def test_recorded_attempt_resets_the_failure_bound():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    for n in range(3):
        b.record_test("T-0001", failing(), max_attempts=3, now=at(n))
    b.attempt("T-0001", agent="debugger", note="fix", max_attempts=3, session="s", now=at(4))
    for n in range(3):
        b.record_test("T-0001", failing() | {"started_at": at(5 + n).isoformat()}, max_attempts=3, now=at(5 + n))
    assert b.get("T-0001").state == TESTING


def test_zero_attempts_means_no_correction_allowed():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    with pytest.raises(AttemptLimitError):
        b.attempt("T-0001", agent=None, note="", max_attempts=0, session="s", now=at())


# --- kesinti ve kurtarma -----------------------------------------------------

def test_interrupted_only_when_heartbeat_is_stale():
    b = board_with("a", "b", ("c", {"agent": "reviewer"}))
    b.start("T-0001", session="old", now=at(0))
    b.start("T-0003", session="new", now=at(0))
    stale = timedelta(minutes=30)
    # Başka oturuma ait ama nabzı taze: kesinti değil, "başka canlı oturumda aktif".
    assert b.interrupted("new", at(5), stale) == []
    assert [t.id for t in b.active_elsewhere("new", at(5), stale)] == ["T-0001"]
    assert b.active_elsewhere(None, at(5), stale) == []
    assert {t.id for t in b.interrupted(None, at(31), stale)} == {"T-0001", "T-0003"}
    b.heartbeat("T-0003", session="new", now=at(30))
    assert [t.id for t in b.interrupted("new", at(31), stale)] == ["T-0001"]
    assert b.active_elsewhere("new", at(31), stale) == []


def test_recover_preserves_evidence_attempts_and_completed_work():
    b = board_with(("done", {"requires_tests": False}), "wip")
    b.start("T-0001", session="old", now=at())
    b.complete("T-0001", SETTINGS, session="old", now=at(1), fingerprint=CONTENT)
    b.start("T-0002", session="old", now=at(2))
    b.record_test("T-0002", failing(), max_attempts=3, now=at(3))
    b.attempt("T-0002", agent="debugger", note="half done", max_attempts=3, session="old", now=at(4))
    ids = [t.id for t in b.interrupted("new", at(40), timedelta(minutes=30))]
    assert ids == ["T-0002"]
    b.recover(ids, session="new", now=at(6))
    t = b.get("T-0002")
    assert t.state == PENDING and t.session is None
    assert len(t.evidence) == 1 and len(t.attempts) == 1
    assert "recovered after interruption" in t.history[-1]["note"]
    assert b.get("T-0001").state == COMPLETED
    with pytest.raises(TaskError):
        b.recover(["T-0001"], session="new", now=at(7))
    # Kurtarılan görev yeni oturumda yeniden alınabilir; deneme sayacı korunduğu için sınır sürer.
    b.start("T-0002", session="new", now=at(8))
    b.attempt("T-0002", agent="debugger", note="2", max_attempts=2, session="new", now=at(9))
    with pytest.raises(AttemptLimitError):
        b.attempt("T-0002", agent="debugger", note="3", max_attempts=2, session="new", now=at(10))


# --- kalıcılık ve eşzamanlılık ----------------------------------------------

def test_store_requires_init(project):
    with pytest.raises(TaskError, match="agentnexus init"):
        with TaskStore(project).transaction():
            pass


def test_store_transaction_round_trip_and_rollback(project):
    init_project(project)
    store = TaskStore(project)
    with store.transaction() as b:
        b.add("a", now=at())
    with pytest.raises(TaskError):
        with store.transaction() as b:
            b.add("b", now=at())
            b.get("T-0099")
    assert list(store.load().tasks) == ["T-0001"]


def test_attempt_limit_failure_is_persisted(project):
    init_project(project)
    store = TaskStore(project)
    with store.transaction() as b:
        b.add("a", now=at())
        b.start("T-0001", session="s", now=at())
    with pytest.raises(AttemptLimitError):
        with store.transaction() as b:
            b.attempt("T-0001", agent=None, note="", max_attempts=0, session="s", now=at())
    assert store.load().get("T-0001").state == FAILED


def test_concurrent_writers_do_not_lose_updates(project):
    init_project(project)
    store = TaskStore(project)
    errors = []

    def worker(n):
        try:
            for i in range(10):
                with store.transaction() as b:
                    b.add(f"w{n}-{i}", now=at())
        except Exception as exc:  # pragma: no cover - teşhis için
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    board = store.load()
    assert len(board.tasks) == 40 and board.next_id == 41


def test_leftover_lock_file_does_not_block(project):
    """Kilit dosyası kalıcıdır; kilidi tutan süreç yoksa içerik önemsizdir."""
    init_project(project)
    state_file(project, "tasks.lock").write_text("999999\n", encoding="utf-8")
    with TaskStore(project, lock_timeout=1).transaction() as b:
        b.add("a", now=at())


@pytest.mark.skipif(os.name == "nt", reason="flock semantics checked on POSIX")
def test_held_lock_times_out(project):
    import fcntl
    init_project(project)
    lock = state_file(project, "tasks.lock")
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(TaskError, match="timed out"):
            with TaskStore(project, lock_timeout=0.2).transaction():
                pass
    finally:
        os.close(fd)
    with TaskStore(project, lock_timeout=1).transaction() as b:  # bırakıldıktan sonra alınır
        b.add("a", now=at())


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinked_task_file_is_refused(project, tmp_path):
    init_project(project)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    os.symlink(outside, project / ".agentnexus" / "tasks.json")
    with pytest.raises(Exception):
        with TaskStore(project).transaction() as b:
            b.add("a", now=at())
    assert outside.read_text(encoding="utf-8") == "{}"


# --- bağımsız inceleme bulgularının regresyon testleri ----------------------

def test_review_invalidated_by_later_correction():
    b = board_with(("a", {"agent": "developer", "priority": "high"}))
    b.start("T-0001", session="s", now=at())
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=at(1), fingerprint=CONTENT)
    b.attempt("T-0001", agent="debugger", note="rewrite", max_attempts=3, session="s", now=at(2))
    b.record_test("T-0001", passing() | {"started_at": at(3).isoformat()}, max_attempts=3, now=at(3))
    with pytest.raises(GateError, match="no longer count"):   # düzeltme yeni tur başlatır
        b.complete("T-0001", SETTINGS, session="s", now=at(4), fingerprint=CONTENT)


@pytest.mark.parametrize("reviewer", ["developer", "developer-2", "anyone"])
def test_only_accepted_reviewers_count(reviewer):
    b = board_with(("a", {"priority": "critical", "requires_tests": False}))  # ajan atanmamış
    b.start("T-0001", session="s", now=at())
    b.record_review("T-0001", reviewer=reviewer, verdict="approve", summary="", now=at(1), fingerprint=CONTENT)
    assert _gate(b, "T-0001")["review"] == gates.FAIL


def test_user_approval_is_accepted_only_when_interactive():
    """v0.2.1 sıkılaştırma: kullanıcı onayı ancak etkileşimli terminalde verilirse
    kaydedilir; bir ajanın `--reviewer user` yazması reddedilir (v0.2.0'da kabul ediliyordu)."""
    b = board_with(("a", {"priority": "critical", "requires_tests": False}))
    b.start("T-0001", session="s", now=at())
    with pytest.raises(TaskError, match="interactively"):
        b.record_review("T-0001", reviewer="user", verdict="approve", summary="agent pretending", now=at(1), fingerprint=CONTENT)
    assert _gate(b, "T-0001")["review"] == gates.FAIL
    b.record_review("T-0001", reviewer="user", verdict="approve", summary="looked at diff", now=at(1),
                    user_confirmed=True, fingerprint=CONTENT)
    assert _gate(b, "T-0001")["review"] == gates.PASS
    assert _gate(b, "T-0001")["approval"] == gates.PASS


def test_configured_test_command_must_match():
    settings = validate_settings({"quality_gates": {"test_command": ["pytest", "-q"]}})
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing() | {"command": ["true"]}, max_attempts=3, now=at(1))
    assert {r.gate: r.status for r in gates.evaluate(b.get("T-0001"), settings, fingerprint=CONTENT)}["tests"] == gates.FAIL
    b.record_test("T-0001", passing() | {"command": ["pytest", "-q"]}, max_attempts=3, now=at(2))
    assert {r.gate: r.status for r in gates.evaluate(b.get("T-0001"), settings, fingerprint=CONTENT)}["tests"] == gates.PASS


def test_unconfigured_test_command_is_disclosed():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", passing(), max_attempts=3, now=at(1))
    detail = next(r.detail for r in gates.evaluate(b.get("T-0001"), SETTINGS, fingerprint=CONTENT) if r.gate == "tests")
    assert "test_command configured" in detail


def test_full_attempt_budget_is_available_despite_reproduction_runs():
    """nexus-dev'in verify'ı + nexus-fix'in yeniden üretme verify'ı bütçeyi yememeli."""
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.record_test("T-0001", failing(), max_attempts=3, now=at(1))   # nexus-dev
    b.record_test("T-0001", failing(), max_attempts=3, now=at(2))   # nexus-fix reproduce
    for n in range(3):
        b.attempt("T-0001", agent="debugger", note=str(n), max_attempts=3, session="s", now=at(10 + 2 * n))
        assert b.get("T-0001").state != FAILED
        b.record_test("T-0001", failing() | {"started_at": at(11 + 2 * n).isoformat()}, max_attempts=3,
                      now=at(11 + 2 * n))
    assert b.get("T-0001").state == FAILED
    assert "after 3 correction attempt" in b.get("T-0001").history[-1]["note"]


def test_test_run_started_before_correction_does_not_count():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.attempt("T-0001", agent="debugger", note="fix", max_attempts=3, session="s", now=at(5))
    early = passing() | {"started_at": at(4).isoformat()}  # koşu düzeltmeden önce başladı
    b.record_test("T-0001", early, max_attempts=3, now=at(6))
    assert _gate(b, "T-0001")["tests"] == gates.FAIL


def test_completed_task_dependencies_are_immutable():
    b = board_with(("a", {"requires_tests": False}), "b")
    b.start("T-0001", session="s", now=at())
    b.complete("T-0001", SETTINGS, session="s", now=at(1), fingerprint=CONTENT)
    with pytest.raises(TaskError):
        b.set_depends("T-0001", ["T-0002"], at(2))


def test_active_task_cannot_gain_unfinished_dependency():
    b = board_with("a", "b")
    b.start("T-0001", session="s", now=at())
    with pytest.raises(TaskError, match="unfinished"):
        b.set_depends("T-0001", ["T-0002"], at(1))


def test_scope_overlap_is_case_insensitive():
    b = board_with(("a", {"files": ["src/App.py"]}), ("b", {"files": ["src/app.py"]}))
    b.start("T-0001", session="s1", now=at())
    with pytest.raises(ConflictError):
        b.start("T-0002", session="s2", now=at())


def test_failed_task_needs_reopen_with_reason():
    b = board_with("a")
    b.start("T-0001", session="s", now=at())
    b.fail("T-0001", reason="x", session="s", now=at(1))
    with pytest.raises(TaskError):
        b.transition("T-0001", PENDING, session="s", now=at(2))
    b.reopen("T-0001", reason="new info", session="s", now=at(3))
    assert b.get("T-0001").state == PENDING


def test_blocking_cascades_through_chain():
    b = board_with("a", ("b", {"depends_on": ["T-0001"]}), ("c", {"depends_on": ["T-0002"]}))
    b.start("T-0001", session="s", now=at())
    b.fail("T-0001", reason="x", session="s", now=at(1))
    assert b.get("T-0002").state == BLOCKED and b.get("T-0003").state == BLOCKED
    b.reopen("T-0001", reason="retry", session="s", now=at(2))
    assert b.get("T-0002").state == PENDING and b.get("T-0003").state == PENDING


@pytest.mark.parametrize("field,value", [("files", "src"), ("significant", "false"), ("depends_on", "T-0001")])
def test_wrong_field_types_rejected(field, value):
    data = json.loads(board_with("a").to_json())
    data["tasks"][0][field] = value
    with pytest.raises(TaskError, match=field):
        Board.from_json(json.dumps(data))


def test_next_id_never_reuses_existing_ids():
    data = json.loads(board_with("a", "b", "c").to_json())
    data["tasks"] = [data["tasks"][2]]  # yalnız T-0003 kaldı
    data["next_id"] = 2
    b = Board.from_json(json.dumps(data))
    t, _ = b.add("new", now=at())
    assert t.id == "T-0004"
