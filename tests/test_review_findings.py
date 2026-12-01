"""v0.2.1 bağımsız güvenlik ve mimari incelemelerinin DOĞRULANAN bulguları için regresyon testleri.

Her test, incelemede gerçekten çalıştırılıp gösterilmiş bir atlatmayı yeniden dener.
Bulgu numaraları AGENTNEXUS_TECHNICAL_HANDOVER.md'deki tabloyla eşleşir (S = güvenlik, A = mimari).
"""

from conftest import state_file
import io
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone

import pytest

from agentnexus import gates
from agentnexus.approvals import find_issuer, parse_review_command
from agentnexus.cli import main
from agentnexus.fingerprint import scope_fingerprint
from agentnexus.guards import Denied, check_write
from agentnexus.settings import validate_settings
from agentnexus.tasks import (
    FAILED, PENDING, AttemptBudgetError, Board, GateError, OwnershipError, TaskError,
)

from test_approvals import SESSION, write_transcript, write_review_report

PY = sys.executable
T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
DEFAULT = validate_settings({})
PASS_CMD = [PY, "-c", "print('ok')"]
FAIL_CMD = [PY, "-c", "import sys; sys.exit(1)"]


def at(seconds=0):
    return T0 + timedelta(seconds=seconds)


def run(*args):
    return main([str(a) for a in args])


def out_json(capsys, *args):
    capsys.readouterr()
    code = run(*args)
    return code, json.loads(capsys.readouterr().out)


def gate(capsys, project, name, task="T-0001"):
    _, data = out_json(capsys, "task", "gates", task, "--project-dir", project, "--json")
    return next(g for g in data["gates"] if g["gate"] == name)


@pytest.fixture
def proj(project, monkeypatch, isolated_home):
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    run("init", "--project-dir", project)
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    return project


def passing(when):
    return {"source": "executed", "command": ["pytest"], "exit_code": 0, "duration_s": 1.0, "failing": [],
            "tail": "", "started_at": when.isoformat()}


# === A1 (kritik): kanıt kod durumuna bağlı değildi ==============================

def test_a1_evidence_is_void_when_files_change_afterwards(proj, capsys, isolated_home):
    p = str(proj)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--priority", "high", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD) == 0
    run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve", "--project-dir", p)
    write_review_report(isolated_home, proj)
    (proj / "src" / "app.py").write_text("VALUE = 2  # changed after the test and the review\n", encoding="utf-8")
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3
    assert "changed after the last passing test run" in gate(capsys, proj, "tests")["detail"]
    assert "changed after the last review" in gate(capsys, proj, "review")["detail"]
    # Yeniden test + yeniden inceleme → geçer.
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD) == 0
    run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve", "--project-dir", p)
    write_review_report(isolated_home, proj)
    assert run("task", "complete", "T-0001", "--project-dir", p) == 0


def test_a1_reviewer_scenario_r1_finding_fix_resolve_without_retest(proj, capsys):
    """İncelemedeki R1: test geçti → değişiklik istendi → kod değişti → bulgu kapatıldı → onay → complete."""
    p = str(proj)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--priority", "high", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD)
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "changes-requested", "--project-dir", p)
    run("task", "finding", "T-0001", "--severity", "critical", "--summary", "broken", "--project-dir", p)
    (proj / "src" / "app.py").write_text("VALUE = 'rewritten'\n", encoding="utf-8")
    run("task", "resolve", "T-0001", "F-1", "--note", "rewritten", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", p)
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3      # test yeni tur için koşulmadı
    assert "no test run recorded for the current round" in gate(capsys, proj, "tests")["detail"]


@pytest.mark.parametrize("via", ["reopen", "recover"])
def test_a1_old_evidence_does_not_survive_a_new_round(proj, capsys, via):
    """R2: complete → reopen → start → complete eski kanıtla geçiyordu (recover → start de)."""
    p = str(proj)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD)
    if via == "reopen":
        assert run("task", "complete", "T-0001", "--project-dir", p) == 0
        run("task", "reopen", "T-0001", "--reason", "regression found", "--project-dir", p)
    else:
        run("task", "recover", "--apply", "--ids", "T-0001", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3
    assert "no longer count" in gate(capsys, proj, "tests")["detail"]
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD) == 0
    assert run("task", "complete", "T-0001", "--project-dir", p) == 0


def test_fingerprint_covers_scope_and_ignores_noise(tmp_path):
    (tmp_path / "src" / "__pycache__").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text("a", encoding="utf-8")
    (tmp_path / "other.py").write_text("o", encoding="utf-8")
    base = scope_fingerprint(tmp_path, ["src"])
    (tmp_path / "src" / "__pycache__" / "a.pyc").write_text("cache", encoding="utf-8")       # gürültü: etkilemez
    (tmp_path / "other.py").write_text("changed", encoding="utf-8")                          # kapsam dışı: etkilemez
    (tmp_path / ".agentnexus").mkdir()
    assert scope_fingerprint(tmp_path, ["src"]) == base
    (tmp_path / "src" / "new.py").write_text("n", encoding="utf-8")                          # yeni dosya: etkiler
    changed = scope_fingerprint(tmp_path, ["src"])
    assert changed != base
    (tmp_path / "src" / "new.py").unlink()
    assert scope_fingerprint(tmp_path, ["src"]) == base
    (tmp_path / "src" / "a.py").write_text("A", encoding="utf-8")                            # içerik: etkiler
    assert scope_fingerprint(tmp_path, ["src"]) != base
    assert scope_fingerprint(tmp_path, []) is None                         # yazmayan görev
    assert scope_fingerprint(tmp_path, ["missing"]) is not None            # yokluk da bir durumdur
    assert scope_fingerprint(tmp_path, [""]) != scope_fingerprint(tmp_path, ["src"])


def test_fingerprint_gives_up_on_huge_scopes_instead_of_guessing(tmp_path, monkeypatch):
    monkeypatch.setattr("agentnexus.fingerprint.MAX_FILES", 3)
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
    assert scope_fingerprint(tmp_path, [""]) is None


# === S2 / A3 (kritik): onay tekrar oynatma ======================================

def test_s2_one_genuine_approval_cannot_verify_a_later_fake_one(proj, capsys, isolated_home):
    """Gerçek Fable onayı → düzeltme → başka ajan yeni bir "orkestratör" onayı kaydeder
    (kendi transcript satırı desene uymaz). Eski gerçek komut yeni kaydı doğrulamamalı."""
    p = str(proj)
    run("task", "add", "core", "--priority", "critical", "--no-tests", "--agent", "developer", "--files", "src",
        "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", p)
    write_transcript(isolated_home, proj)                                   # gerçek orkestratör komutu
    assert gate(capsys, proj, "approval")["status"] == "pass"
    run("task", "verify-approval", "T-0001", "--project-dir", p)            # E-2 doğrulandı ve komutu tüketti
    run("task", "attempt", "T-0001", "--agent", "debugger", "--note", "rewrite", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", p)
    # Geliştirici: R=orchestrator; agentnexus task review T-0001 --reviewer $R --verdict approve
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", p)
    write_transcript(isolated_home, proj, model="claude-sonnet-5-5", agent_type="nexus-developer", agent_id="dev1",
                     command="R=orchestrator; agentnexus task review T-0001 --reviewer $R --verdict approve")
    approval = gate(capsys, proj, "approval")
    assert approval["status"] == "fail" and "unverified" in approval["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3


def test_s2_each_tool_call_verifies_at_most_one_record(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    projects = tmp_path / ".claude" / "projects"
    write_transcript(tmp_path, project, when=at(0))
    first = find_issuer(SESSION, projects, project, "T-0001", "approve", at(1).isoformat())
    assert first and first["model"] == "claude-fable-5-2"
    again = find_issuer(SESSION, projects, project, "T-0001", "approve", at(60).isoformat(),
                        consumed={first["tool_use_id"]})
    assert again is None


@pytest.mark.parametrize("words,expected", [
    (["agentnexus", "task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve"],
     {"task_id": "T-0001", "reviewer": "orchestrator", "verdict": "approve"}),
    (["/usr/local/bin/agentnexus", "task", "review", "--project-dir", "/p", "T-0001", "--reviewer=nexus-orchestrator",
      "--verdict=approve", "--summary", "T-0002 is unrelated"],
     {"task_id": "T-0001", "reviewer": "orchestrator", "verdict": "approve"}),
    # A3: görev kimliği özet metninde geçiyor — konumsal argüman T-0002'dir.
    (["agentnexus", "task", "review", "T-0002", "--reviewer", "orchestrator", "--verdict", "approve", "--summary",
      "same as T-0001"], {"task_id": "T-0002", "reviewer": "orchestrator", "verdict": "approve"}),
    (["echo", "agentnexus", "task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve"], None),
    (["agentnexus", "task", "show", "T-0001"], None),
    (["agentnexus", "task", "review", "T-0001", "--reviewer", "orchestrator"], None),
    (["agentnexus", "task", "review", "T-0001", "T-0002", "--reviewer", "orchestrator", "--verdict", "approve"], None),
])
def test_a3_review_command_is_parsed_positionally(words, expected):
    assert parse_review_command(words) == expected


def test_a3_echoed_or_summarised_commands_are_not_approvals(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    projects = tmp_path / ".claude" / "projects"
    for i, command in enumerate([
        "echo agentnexus task review T-0001 --reviewer orchestrator --verdict approve",
        "agentnexus task review T-0002 --reviewer orchestrator --verdict approve --summary 'like T-0001'",
        "agentnexus task finding T-0001 --severity low --summary 'agentnexus task review T-0001 --reviewer "
        "orchestrator --verdict approve'",
    ]):
        write_transcript(tmp_path, project, command=command, when=at(i), agent_id=f"x{i}")
    assert find_issuer(SESSION, projects, project, "T-0001", "approve", at(10).isoformat()) is None


def test_s2_command_issued_after_the_record_does_not_count(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    write_transcript(tmp_path, project, when=at(60))                        # kayıttan 60 sn SONRA verilmiş
    assert find_issuer(SESSION, tmp_path / ".claude" / "projects", project, "T-0001", "approve",
                       at(0).isoformat()) is None


# === S4 / S6 / S7 (yüksek/orta): yazma koruması atlatmaları ======================

@pytest.mark.parametrize("path", [
    ".AGENTNEXUS/tasks.json", ".AgentNexus/Config.JSON", ".agentnexuſ/tasks.json",   # ſ → s
    ".Claude/settings.json", ".CLAUDE/agents/x.md", ".agentnexus/memory/Task-Board.MD",
    ".agentnexus/tasks.json ", ".agentnexus/reviews/T-0001.md", ".agentnexus/memory/../tasks.json",
])
def test_s4_case_and_unicode_variants_of_protected_paths(project, path):
    with pytest.raises(Denied):
        check_write(path, project, project, [""])


def test_s4_claude_md_case_variant_needs_explicit_scope(project):
    with pytest.raises(Denied, match="CLAUDE.md"):
        check_write("claude.md", project, project, [""])


@pytest.mark.parametrize("path", [".git/hooks/pre-commit", ".git/config", "vendor/lib/.git/hooks/post-checkout",
                                  ".GIT/hooks/pre-push"])
def test_s7_git_internals_are_protected(project, path):
    with pytest.raises(Denied, match=r"\.git"):
        check_write(path, project, project, [""])


def test_s6_protections_hold_when_the_session_cwd_is_above_the_project(tmp_path, monkeypatch):
    """Oturum monorepo kökünde açık, AgentNexus projesi alt dizinde: koruma tamamen kapalıydı."""
    mono = tmp_path / "mono"
    project = mono / "services" / "billing"
    project.mkdir(parents=True)
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s")
    run("init", "--project-dir", project)
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", project)
    run("task", "start", "T-0001", "--project-dir", project)

    def hook(file_path):
        payload = json.dumps({"cwd": str(mono), "tool_input": {"file_path": file_path}}).encode()
        return subprocess.run([PY, "-m", "agentnexus", "hook", "guard-write"], input=payload, cwd=mono,
                              capture_output=True).returncode

    assert hook("services/billing/.agentnexus/tasks.json") == 2
    assert hook("services/billing/.claude/settings.json") == 2
    assert hook("services/billing/.git/hooks/pre-commit") == 2
    assert hook("services/billing/docs/x.md") == 2            # kök hedeften bulundu: kapsam da zorlanır
    assert hook("services/billing/src/ok.py") == 0
    assert hook("unrelated/file.txt") == 0                     # hiçbir AgentNexus projesinin içinde değil


# === A5 (yüksek): inceleme kapısı sırayı ve itirazı korumuyordu ==================

def test_a5_review_before_the_work_starts_is_rejected():
    b = Board()
    b.add("x", now=at(), priority="high")
    with pytest.raises(TaskError, match="while the task is active"):
        b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=at(1))


def test_a5_an_objection_is_not_cancelled_by_another_reviewers_approval(tmp_path, isolated_home):
    b = Board()
    b.add("x", now=at(), priority="high", requires_tests=False)
    b.start("T-0001", session="s", now=at())
    b.record_review("T-0001", reviewer="reviewer", verdict="changes-requested", summary="", now=at(1))
    b.record_review("T-0001", reviewer="security", verdict="approve", summary="", now=at(2))
    result = next(r for r in gates.evaluate(b.get("T-0001"), DEFAULT) if r.gate == "review")
    assert result.status == gates.FAIL and "changes requested by reviewer" in result.detail
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=at(3),
                    fingerprint="fixture-content")
    write_review_report(isolated_home, tmp_path, b.get("T-0001"), authenticate=True)
    assert next(r for r in gates.evaluate(b.get("T-0001"), DEFAULT, "fixture-content")
                if r.gate == "review").status == gates.PASS


def test_a5_review_record_written_by_the_implementer_is_rejected(proj, capsys, isolated_home):
    """Bash'i olan uygulayıcı `--reviewer reviewer` yazarsa: transcript kaydı kimin yazdığını gösterir."""
    p = str(proj)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--priority", "high", "--no-tests",
        "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", p)
    write_transcript(isolated_home, proj, agent_type="nexus-developer", model="claude-sonnet-5-5",
                     command="agentnexus task review T-0001 --reviewer reviewer --verdict approve")
    review = gate(capsys, proj, "review")
    assert review["status"] == "fail" and "written by the implementing agent" in review["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3


# === A4 (yüksek): varsayılan test kapısı "herhangi bir komut" ====================

def test_a4_unpinned_passing_run_must_use_the_failing_command(proj, capsys):
    p = str(proj)
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", *FAIL_CMD) == 5
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", PY, "-c", "pass") == 0   # başka komut
    tests = gate(capsys, proj, "tests")
    assert tests["status"] == "fail" and "the failing run used" in tests["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", p) == 3


def test_a4_test_command_can_be_pinned_and_is_then_exclusive(proj, capsys):
    p = str(proj)
    assert run("config", "test-command", "--project-dir", p, "--", *PASS_CMD) == 0
    _, settings = out_json(capsys, "config", "show", "--project-dir", p, "--json")
    assert settings["quality_gates"]["test_command"] == PASS_CMD
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", PY, "-c", "pass") == 1
    assert run("task", "verify", "T-0001", "--project-dir", p) == 0
    assert run("task", "complete", "T-0001", "--project-dir", p) == 0
    assert run("config", "test-command", "--project-dir", p, "--clear") == 0
    _, settings = out_json(capsys, "config", "show", "--project-dir", p, "--json")
    assert settings["quality_gates"]["test_command"] is None
    assert run("config", "test-command", "--project-dir", p) == 1            # komut verilmedi
    events = [json.loads(line) for line in state_file(proj, "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(e["event"] == "config_changed" for e in events) == 2          # değişiklik iz bırakır


# === A6 (yüksek): görev sahipliği çitlenmemişti ===================================

def _two_sessions():
    b = Board()
    b.add("x", now=at(), requires_tests=False)
    b.start("T-0001", session="A", now=at())
    b.recover(["T-0001"], session="B", now=at(1))
    b.start("T-0001", session="B", now=at(2))
    return b


def test_a6_zombie_session_cannot_reclaim_a_task_with_a_heartbeat():
    b = _two_sessions()
    with pytest.raises(OwnershipError):
        b.heartbeat("T-0001", session="A", now=at(3))
    assert b.get("T-0001").session == "B"


def test_a6_old_session_cannot_verify_attempt_or_complete():
    b = _two_sessions()
    with pytest.raises(OwnershipError):
        b.record_test("T-0001", passing(at(3)), max_attempts=3, now=at(3), session="A")
    with pytest.raises(OwnershipError):
        b.attempt("T-0001", agent="debugger", note="", max_attempts=3, session="A", now=at(3))
    with pytest.raises(OwnershipError):
        b.complete("T-0001", DEFAULT, session="A", now=at(3))
    with pytest.raises(OwnershipError):
        b.transition("T-0001", PENDING, session="A", now=at(3))              # move ile devralma
    b.transition("T-0001", PENDING, session="A", now=at(3), force=True)
    assert b.get("T-0001").state == PENDING


def test_a6_verify_result_from_a_displaced_session_is_not_recorded(proj, capsys):
    """C6: verify kilitsiz koşarken görev başka oturuma geçti; eski koşu yeni tura yazılıyordu."""
    p = str(proj)
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p, "--session", "OLD")
    takeover = (f"import subprocess,sys; a=[sys.executable,'-m','agentnexus','task']; "
                f"subprocess.run(a+['recover','--apply','--ids','T-0001','--force','--session','NEW','--project-dir',r'{p}']); "
                f"subprocess.run(a+['start','T-0001','--session','NEW','--project-dir',r'{p}'])")
    assert run("task", "verify", "T-0001", "--project-dir", p, "--session", "OLD", "--", PY, "-c", takeover) == 1
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", p, "--json")
    assert task["session"] == "NEW" and task["evidence"] == []


def test_a6_sessionless_caller_cannot_take_over_a_live_task(proj, capsys, monkeypatch):
    p = str(proj)
    run("task", "add", "x", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    monkeypatch.delenv("AGENTNEXUS_SESSION")
    capsys.readouterr()
    assert run("task", "recover", "--apply", "--ids", "T-0001", "--project-dir", p) == 1
    assert "--force" in capsys.readouterr().err
    assert run("task", "recover", "--apply", "--ids", "T-0001", "--project-dir", p, "--force") == 0


# === A7 (yüksek/orta): çalışan görev "kesintiye uğramış" görünüyordu ==============

def test_a7_every_cli_write_refreshes_the_heartbeat():
    b = Board()
    b.add("x", now=at(), priority="high")
    b.start("T-0001", session="s", now=at(0))
    stale = timedelta(minutes=30)
    b.record_test("T-0001", passing(at(29 * 60)), max_attempts=3, now=at(29 * 60), session="s")
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=at(40 * 60))
    assert b.interrupted("other", at(60 * 60), stale) == []                   # 20 dk önce inceleme kaydedildi
    b.add_finding("T-0001", severity="low", summary="x", agent=None, now=at(65 * 60))
    assert b.interrupted("other", at(90 * 60), stale) == []
    assert [t.id for t in b.interrupted("other", at(100 * 60), stale)] == ["T-0001"]


def test_a7_guard_hooks_keep_the_sessions_tasks_alive(proj):
    p = str(proj)
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p, "--session", "live-session")
    path = state_file(proj, "tasks.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tasks"][0]["heartbeat_at"] = "2020-01-01T00:00:00+00:00"
    path.write_text(json.dumps(data), encoding="utf-8")
    payload = json.dumps({"cwd": p, "session_id": "live-session", "tool_input": {"file_path": "src/a.py"}}).encode()
    assert subprocess.run([PY, "-m", "agentnexus", "hook", "guard-write"], input=payload, cwd=proj).returncode == 0
    assert not json.loads(path.read_text(encoding="utf-8"))["tasks"][0]["heartbeat_at"].startswith("2020")
    # Başka oturumun araç çağrısı bu görevin nabzını tazelemez.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tasks"][0]["heartbeat_at"] = "2020-01-01T00:00:00+00:00"
    path.write_text(json.dumps(data), encoding="utf-8")
    payload = json.dumps({"cwd": p, "session_id": "someone-else", "tool_input": {"file_path": "src/a.py"}}).encode()
    subprocess.run([PY, "-m", "agentnexus", "hook", "guard-write"], input=payload, cwd=proj)
    assert json.loads(path.read_text(encoding="utf-8"))["tasks"][0]["heartbeat_at"].startswith("2020")


def test_a7_verify_refreshes_the_heartbeat_before_a_long_run(proj, capsys):
    p = str(proj)
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    path = state_file(proj, "tasks.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tasks"][0]["heartbeat_at"] = "2020-01-01T00:00:00+00:00"
    path.write_text(json.dumps(data), encoding="utf-8")
    probe = f"import json; print(json.load(open(r'{path}'))['tasks'][0]['heartbeat_at'])"
    run("task", "verify", "T-0001", "--project-dir", p, "--", PY, "-c", probe)
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", p, "--json")
    assert not task["evidence"][0]["tail"].startswith("2020")                 # koşu BAŞLARKEN tazelenmişti


# === A8 (orta): guard-write kapsamı tüm oturumların birleşimiydi ===================

def test_a8_another_terminals_scope_does_not_authorise_this_agent(proj):
    p = str(proj)
    run("task", "add", "a", "--agent", "developer", "--files", "src/a", "--project-dir", p)
    run("task", "add", "b", "--agent", "developer", "--files", "src/b", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p, "--session", "TERM1")
    run("task", "start", "T-0002", "--project-dir", p, "--session", "TERM2")

    def hook(session, file_path):
        payload = json.dumps({"cwd": p, "session_id": session, "tool_input": {"file_path": file_path}}).encode()
        return subprocess.run([PY, "-m", "agentnexus", "hook", "guard-write"], input=payload, cwd=proj,
                              capture_output=True).returncode

    assert hook("TERM1", "src/a/x.py") == 0
    assert hook("TERM1", "src/b/x.py") == 2          # önceden: birleşim yüzünden izin veriliyordu
    assert hook("TERM2", "src/b/x.py") == 0
    assert hook("UNKNOWN", "src/b/x.py") == 0        # oturum eşleşmezse birleşime düşülür (kısıtlayıcı taraf)
    assert hook("UNKNOWN", "docs/x.md") == 2


def test_a8_design_and_docs_tasks_without_files_only_claim_memory(project):
    b = Board()
    b.add("design", now=at(), agent="architect")
    b.add("docs", now=at(), agent="documentation")
    b.add("code", now=at(), agent="developer", files=["src"])
    assert b.get("T-0001").write_scopes() == [".agentnexus/memory"]
    b.start("T-0001", session="s", now=at())
    b.start("T-0003", session="s", now=at())          # önceden: dosyasız tasarım görevi her şeyi kilitlerdi
    with pytest.raises(Denied):
        check_write("src/app.py", project, project, b.get("T-0001").write_scopes())


# === A9 (orta): düzeltme sınırı reopen ile aşılıyordu ===============================

def test_a9_exhausted_task_cannot_be_reopened_by_an_agent(proj, capsys, monkeypatch):
    p = str(proj)
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["self_healing"] = {"max_attempts": 1}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    run("task", "add", "x", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "attempt", "T-0001", "--project-dir", p)
    assert run("task", "verify", "T-0001", "--project-dir", p, "--", *FAIL_CMD) == 4      # sınır: failed
    capsys.readouterr()
    assert run("task", "reopen", "T-0001", "--reason", "one more try", "--project-dir", p) == 1
    assert "must be decided by the user" in capsys.readouterr().err
    # Kullanıcı kendi terminalinde: bütçe sıfırlanır ve bu geçmişe yazılır.
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    assert run("task", "reopen", "T-0001", "--reason", "new information", "--project-dir", p) == 0
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", p, "--json")
    assert task["attempts"] == [] and any("previous attempts archived" in h["note"] for h in task["history"])


def test_a9_board_level():
    b = Board()
    b.add("x", now=at())
    b.start("T-0001", session="s", now=at())
    b.attempt("T-0001", agent=None, note="", max_attempts=1, session="s", now=at(1))
    b.fail("T-0001", reason="still broken", session="s", now=at(2))
    with pytest.raises(AttemptBudgetError):
        b.reopen("T-0001", reason="again", session="s", now=at(3), max_attempts=1)
    assert b.get("T-0001").state == FAILED
    b.reopen("T-0001", reason="again", session="s", now=at(3), max_attempts=1, user_confirmed=True)
    assert b.get("T-0001").state == PENDING


# === A2 (yüksek): "etkileşimli" kullanıcı onayının sahte terminalle üretilmesi =======

@pytest.mark.skipif(os.name != "posix", reason="process ancestry check is POSIX-only")
def test_a2_approval_refused_when_an_ancestor_process_is_claude_code(proj, capsys, monkeypatch):
    """Ajan ortam değişkenlerini silip sözde-terminal açsa da üst süreç zincirinde Claude Code görünür."""
    import agentnexus.cli_tasks as ct
    monkeypatch.delenv("AGENTNEXUS_SESSION", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    chain = {str(os.getpid()): "500 /usr/bin/python3", "500": "400 /bin/zsh", "400": "300 /opt/claude/bin/claude",
             "300": "1 /sbin/launchd"}

    class Result:
        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(ct.subprocess, "run", lambda cmd, **kw: Result(chain.get(cmd[-1], "")))
    assert ct._launched_from_claude_code() is True
    assert ct._is_interactive() is False
    chain["400"] = "300 /Applications/iTerm.app/iTerm2"
    assert ct._launched_from_claude_code() is False
    assert ct._is_interactive() is True


def test_a2_gate_message_tells_agents_not_to_approve(proj, capsys):
    p = str(proj)
    run("task", "add", "core", "--priority", "critical", "--no-tests", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", p)
    detail = gate(capsys, proj, "approval")["detail"]
    assert "agents must not run that command" in detail and "approve it yourself" not in detail


# === A10 (orta): kalan iki yarış =====================================================

def test_a10_latest_test_run_is_chosen_by_start_time_not_record_order():
    """C5: önce başlayıp geç biten GEÇEN koşu, sonra başlayıp erken biten BAŞARISIZ koşudan sonra kaydedildi."""
    b = Board()
    b.add("x", now=at())
    b.start("T-0001", session="s", now=at())
    failing = {"source": "executed", "command": ["pytest"], "exit_code": 1, "duration_s": 1.0, "failing": [],
               "tail": "", "started_at": at(10).isoformat()}
    b.record_test("T-0001", failing, max_attempts=3, now=at(11), session="s")
    b.record_test("T-0001", passing(at(5)), max_attempts=3, now=at(12), session="s")   # daha eski kodun koşusu
    with pytest.raises(GateError, match="latest test run failed"):
        b.complete("T-0001", DEFAULT, session="s", now=at(13))


def test_a10_user_approval_is_cancelled_if_the_task_changes_while_reading(proj, capsys, monkeypatch):
    p = str(proj)
    run("task", "add", "core", "--priority", "critical", "--no-tests", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)

    def sneaky(prompt=""):
        # Kullanıcı ekranı okurken bir ajan düzeltme kaydeder.
        subprocess.run([PY, "-m", "agentnexus", "task", "attempt", "T-0001", "--project-dir", p], capture_output=True)
        return "T-0001"

    monkeypatch.setattr("builtins.input", sneaky)
    capsys.readouterr()
    assert run("task", "approve", "T-0001", "--project-dir", p) == 1
    assert "changed while you were reviewing" in capsys.readouterr().err
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", p, "--json")
    assert not any(e.get("reviewer") == "user" for e in task["evidence"])


# === A13 (düşük) ve yeni komutlar =====================================================

def test_a13_commands_find_the_project_from_a_subdirectory(proj, capsys, monkeypatch):
    run("task", "add", "visible from below", "--project-dir", proj)
    monkeypatch.chdir(proj / "src")
    capsys.readouterr()
    assert run("task", "list", "--json") == 0
    assert [t["title"] for t in json.loads(capsys.readouterr().out)["tasks"]] == ["visible from below"]
    assert run("memory", "append", "progress", "--text", "note from src/") == 0
    assert "note from src/" in (proj / ".agentnexus" / "memory" / "progress.md").read_text(encoding="utf-8")
    assert not (proj / "src" / ".agentnexus").exists()


def test_existing_key_is_reported_as_not_updated(proj, capsys):
    run("task", "add", "x", "--key", "k:1", "--priority", "low", "--project-dir", proj)
    capsys.readouterr()
    run("task", "add", "x", "--key", "k:1", "--priority", "critical", "--project-dir", proj)
    assert "NOT updated" in capsys.readouterr().out


def test_memory_append_is_atomic_under_concurrency(proj):
    p = str(proj)
    threads = [threading.Thread(target=lambda i=i: subprocess.run(
        [PY, "-m", "agentnexus", "memory", "append", "progress", "--text", f"entry-{i}", "--project-dir", p],
        capture_output=True)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    text = (proj / ".agentnexus" / "memory" / "progress.md").read_text(encoding="utf-8")
    assert all(f"entry-{i}\n" in text for i in range(12)) and text.startswith("# Progress")


def test_memory_append_rejects_other_files(proj):
    with pytest.raises(SystemExit):
        run("memory", "append", "tasks", "--text", "x", "--project-dir", proj)
    assert run("memory", "append", "decisions", "--text", "   ", "--project-dir", proj) == 1


def test_review_packet_for_read_only_reviewers(proj, capsys):
    p = str(proj)
    git = ["git", "-c", "user.email=a@b.c", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", "."], cwd=proj, check=True)
    subprocess.run([*git, "add", "src"], cwd=proj, check=True)
    subprocess.run([*git, "commit", "-qm", "init"], cwd=proj, check=True)
    run("config", "set", "workspace.mode", "shared", "--project-dir", p)   # ortak ağaç paketi (worktree: test_workspace)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--description", "must return 2",
        "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    (proj / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (proj / "src" / "new.py").write_text("NEW = True\n", encoding="utf-8")
    run("task", "verify", "T-0001", "--project-dir", p, "--", *PASS_CMD)
    _, data = out_json(capsys, "task", "packet", "T-0001", "--project-dir", p, "--json")
    packet = (proj / ".agentnexus" / "reviews" / "T-0001.md").read_text(encoding="utf-8")
    assert data["packet"].endswith("T-0001.md")
    assert "must return 2" in packet and "+VALUE = 2" in packet and "?? src/new.py" in packet
    assert "exit 0" in packet and "Content reviewed:" in packet and "hash of the declared files" in packet
    # Paket AgentNexus durum alanında durur: ajanlar Write ile değiştiremez.
    with pytest.raises(Denied):
        check_write(".agentnexus/reviews/T-0001.md", proj, proj, [""])


def test_review_packet_without_git(proj, capsys):
    p = str(proj)
    run("task", "add", "feature", "--agent", "developer", "--files", "src", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("task", "packet", "T-0001", "--project-dir", p) == 0
    assert "Not a git repository" in (proj / ".agentnexus" / "reviews" / "T-0001.md").read_text(encoding="utf-8")


def test_hook_stdin_for_guard_bash_uses_project_root(proj):
    """S3: orkestratör `--project-dir` ile yan projeye geçemez (hook girdisindeki cwd'ye göre)."""
    def hook(command):
        payload = json.dumps({"cwd": str(proj), "tool_input": {"command": command}}).encode()
        return subprocess.run([PY, "-m", "agentnexus", "hook", "guard-bash", "orchestrator"], input=payload,
                              cwd=proj, capture_output=True).returncode

    assert hook("agentnexus task list") == 0
    # Kabukta ters eğik çizgi kaçış karakteridir: Windows yolu da ileri eğik çizgiyle verilir.
    assert hook(f"agentnexus task list --project-dir '{proj.as_posix()}'") == 0
    assert hook("agentnexus task list --project-dir ../side") == 2
    assert hook("agentnexus init --project-dir ../side") == 2
    assert hook("agentnexus task verify T-0001 -- sh -c 'touch pwned'") == 2
    assert not (proj / "pwned").exists()
