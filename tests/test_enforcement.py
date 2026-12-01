"""Kapalı-başarısız zorlama, onay parolası ve sandbox önerisi (v0.2.1 doğrulama aşaması).

Claude Code ajan hook'larını her kipte çalıştırmaz. AgentNexus bunu hook'un
bıraktığı izden bilir; iz yoksa bu SESSİZCE geçilmez.
"""

from conftest import state_file
import json
import os

import pytest

from agentnexus import gates, userauth
from agentnexus.cli import main
from agentnexus.guards import Denied, check_orchestrator_bash, check_writer_bash
from agentnexus.settings import validate_settings
from agentnexus.tasks import Board

from test_approvals import SESSION, T0, mark_guards, write_transcript

DEFAULT = validate_settings({})


def run(*args):
    return main([str(a) for a in args])


def out_json(capsys, *args):
    capsys.readouterr()
    code = run(*args)
    return code, json.loads(capsys.readouterr().out)


def gate(capsys, project, name):
    _, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", project, "--json")
    return next(g for g in data["gates"] if g["gate"] == name)


@pytest.fixture
def proj(project, monkeypatch, isolated_home, tmp_path):
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    monkeypatch.setenv("AGENTNEXUS_USER_DIR", str(tmp_path / "userdir"))
    monkeypatch.setattr(userauth, "ITERATIONS", 2000)
    run("init", "--project-dir", project)
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    return project


def start(project, priority, *extra):
    run("task", "add", "work", "--agent", "developer", "--files", "src", "--priority", priority, "--no-tests",
        "--project-dir", project, *extra)
    run("task", "start", "T-0001", "--project-dir", project)


# --- koruyucu izi yoksa sessizce geçilmez ---------------------------------------

def test_normal_task_without_guards_completes_with_a_visible_warning(proj, capsys):
    start(proj, "normal")
    result = gate(capsys, proj, "enforcement")
    assert result["status"] == "warn" and "NOT observed" in result["detail"]
    capsys.readouterr()
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0
    assert "[WARN] enforcement" in capsys.readouterr().out          # tamamlanır ama uyarı görünür


def test_critical_task_without_guards_fails_closed(proj, capsys, isolated_home):
    """Doğrulanmış Fable onayı olsa bile: koruma çalışmadıysa kritik görev kullanıcı onayı ister."""
    start(proj, "critical")
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", proj)
    from test_approvals import write_review_report
    write_review_report(isolated_home, proj)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", proj)
    write_transcript(isolated_home, proj)
    assert gate(capsys, proj, "approval")["status"] == "pass"
    enforcement = gate(capsys, proj, "enforcement")
    assert enforcement["status"] == "fail" and "needs the user's approval" in enforcement["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 3
    mark_guards(proj)                                                # hook bu oturumda çalıştı
    assert gate(capsys, proj, "enforcement")["status"] == "pass"
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0


def test_guards_of_another_session_or_an_earlier_round_do_not_count(proj, capsys):
    mark_guards(proj, session="some-other-session")
    mark_guards(proj)                                                # bu oturum, ama görev başlamadan ÖNCE
    start(proj, "critical")
    assert gate(capsys, proj, "enforcement")["status"] == "fail"


def test_user_approval_is_the_explicit_alternative(proj, capsys, monkeypatch):
    start(proj, "critical")
    run("task", "review", "T-0001", "--reviewer", "reviewer", "--verdict", "approve", "--project-dir", proj)
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 0
    enforcement = gate(capsys, proj, "enforcement")
    assert enforcement["status"] == "pass" and "the user approved" in enforcement["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0


def test_read_only_roles_need_no_guards(proj, capsys):
    run("task", "add", "audit", "--agent", "security", "--priority", "critical", "--project-dir", proj)
    run("task", "start", "T-0001", "--project-dir", proj)
    assert gate(capsys, proj, "enforcement")["status"] == "skip"


def test_enforcement_priorities_are_configurable(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"enforce_guards_for": ["normal", "high", "critical"]}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    start(proj, "normal")
    assert gate(capsys, proj, "enforcement")["status"] == "fail"
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 3


def test_gate_is_not_evaluated_without_runtime_information():
    b = Board()
    b.add("x", now=T0, priority="critical", requires_tests=False)
    b.start("T-0001", session="s", now=T0)
    assert "enforcement" not in {r.gate for r in gates.evaluate(b.get("T-0001"), DEFAULT)}


def test_guard_state_records_which_agents_were_guarded(proj):
    mark_guards(proj, agent_type="nexus-developer")
    mark_guards(proj, agent_type="nexus-debugger")
    state = json.loads(state_file(proj, "guard-state.json").read_text(encoding="utf-8"))
    assert state["sessions"][SESSION]["seen"] == ["write:nexus-developer", "write:nexus-debugger"]


# --- onay parolası: terminal varsayımına alternatif -------------------------------

def test_passphrase_is_never_stored_and_verifies(proj, tmp_path):
    path = userauth.set_passphrase("correct horse battery")
    stored = path.read_text(encoding="utf-8")
    assert "correct horse" not in stored and json.loads(stored)["scheme"] == "pbkdf2-sha256"
    assert userauth.verify("correct horse battery") and not userauth.verify("wrong passphrase")
    if os.name == "posix":   # Windows'ta POSIX izin bitleri yoktur
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ValueError):
        userauth.set_passphrase("short")
    path.write_text("{corrupt", encoding="utf-8")
    assert userauth.verify("correct horse battery") is False       # bozuk dosya: reddet, tahmin etme


def test_pseudo_terminal_alone_cannot_approve_when_a_passphrase_is_set(proj, capsys, monkeypatch):
    """Onaylanan atlatma (A2): ajan terminal denetimini geçse bile parolayı bilmez."""
    userauth.set_passphrase("only the user knows this")
    start(proj, "critical")
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)   # sözde-terminal başarıyla açıldı
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "guess")
    capsys.readouterr()
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 1
    assert "wrong approval passphrase" in capsys.readouterr().err
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", proj, "--json")
    assert not any(e.get("reviewer") == "user" for e in task["evidence"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "only the user knows this")
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 0
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", proj, "--json")
    assert task["evidence"][-1]["verification_source"] == "passphrase"
    assert "approval passphrase" in gate(capsys, proj, "approval")["detail"]


def test_terminal_only_approval_is_labelled_as_not_authentication(proj, capsys, monkeypatch):
    start(proj, "critical")
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    capsys.readouterr()
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 0
    assert "no approval passphrase is set" in capsys.readouterr().out
    assert "not authentication" in gate(capsys, proj, "approval")["detail"]


def test_project_can_require_the_passphrase(proj, capsys, monkeypatch):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"require_approval_passphrase": True}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    start(proj, "critical")
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    capsys.readouterr()
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 1          # parola ayarlı değil
    assert "requires an approval passphrase" in capsys.readouterr().err


def test_passphrase_management_is_user_only(proj, capsys, monkeypatch):
    capsys.readouterr()
    assert run("approval", "set-passphrase") == 1                                # pytest: terminal yok
    assert "your own terminal" in capsys.readouterr().err
    assert run("approval", "status") == 0
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    answers = iter(["first passphrase", "first passphrase"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert run("approval", "set-passphrase") == 0 and userauth.verify("first passphrase")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "not the current one")
    assert run("approval", "clear") == 1 and userauth.is_configured()            # mevcut parola şart
    for command in ("agentnexus approval set-passphrase", "agentnexus approval clear"):
        with pytest.raises(Denied):
            check_writer_bash(command)
        with pytest.raises(Denied):
            check_orchestrator_bash(command, proj, proj)


# --- sandbox önerisi ----------------------------------------------------------------

def test_sandbox_settings_are_printed_not_written(proj, capsys, isolated_home):
    before = sorted(p for p in isolated_home.rglob("*"))
    code, data = out_json(capsys, "sandbox-settings", "--project-dir", proj)
    assert code == 0 and data["sandbox"]["enabled"] is True
    deny = data["sandbox"]["filesystem"]["denyWrite"]
    assert str(proj.resolve() / ".claude") in deny and str(proj.resolve() / ".git" / "hooks") in deny
    assert not any(".agentnexus/tasks.json" in d for d in deny)                  # CLI'yi kırardı
    assert sorted(p for p in isolated_home.rglob("*")) == before                 # hiçbir ayar dosyasına yazılmadı


def test_guard_mark_is_fresh_for_a_task_started_right_after_another(proj, capsys):
    """Canlı doğrulamada bulundu: iz 30 sn'de bir tazeleniyordu; ardışık görevde hook
    çalıştığı hâlde "gözlenmedi" deniyordu (kritik görevde yanlış ret olurdu)."""
    import time
    mark_guards(proj)                                   # önceki görevin sırasında
    start(proj, "critical")
    time.sleep(1.2)
    mark_guards(proj)                                   # bu görevin sırasında, birkaç saniye sonra
    assert gate(capsys, proj, "enforcement")["status"] == "pass"
