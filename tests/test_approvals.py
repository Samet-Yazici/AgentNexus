"""Kritik onayların çalışma modeli doğrulaması ve etkileşimli kullanıcı onayı (v0.2.1).

Yapılandırılmış model ≠ çalışan model. Bir orkestratör onayı ancak Claude Code
oturum transcript'inde onay komutunu veren mesajın modeli doğrulanırsa kapıyı
geçer; doğrulanamayan onay "doğrulanmış" gibi gösterilmez.
"""

from conftest import state_file
import json
from datetime import datetime, timedelta, timezone

import pytest

from agentnexus import gates
from agentnexus.approvals import find_issuer, verify_task_approvals
from agentnexus.cli import main
from agentnexus.settings import validate_settings
from agentnexus.tasks import Board, TaskError

SESSION = "aaaaaaaa-1111-2222-3333-444444444444"
T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
DEFAULT = validate_settings({})


def run(*args):
    return main([str(a) for a in args])


def out_json(capsys, *args):
    capsys.readouterr()
    code = run(*args)
    return code, json.loads(capsys.readouterr().out)


def write_transcript(home, project, *, model="claude-fable-5-2", agent_type="nexus-orchestrator",
                     command=None, when=None, session=SESSION, main_session=False, agent_id="orch1"):
    """Claude Code'un yazdığı biçimde bir transcript: onay komutunu veren asistan mesajı."""
    base = home / ".claude" / "projects" / "-proj"
    when = when or datetime.now(timezone.utc)
    line = {
        "type": "assistant", "cwd": str(project), "sessionId": session,
        "timestamp": when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "message": {"id": "msg_1", "model": model, "role": "assistant", "content": [
            {"type": "text", "text": "Approving."},
            {"type": "tool_use", "id": f"toolu_{agent_id}_{int(when.timestamp() * 1000)}", "name": "Bash", "input": {
                "command": command or "agentnexus task review T-0001 --reviewer orchestrator --verdict approve "
                                      "--summary 'evidence reviewed'"}}]},
    }
    if main_session:
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{session}.jsonl"
    else:
        sub = base / session / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        path = sub / f"agent-{agent_id}.jsonl"
        (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps({"agentType": agent_type, "finished": True}), encoding="utf-8")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")
    return path


def write_review_report(home, project, task=None, *, reviewer="reviewer", authenticate=False):
    """Gerçek salt-okunur karar biçimini üretir; komut aktarmak karar kanıtı değildir.

    Board birim testleri task verir; CLI testlerinde kaydedilmiş son karar okunur.
    authenticate=True yalnız birim testinde gerçek doğrulayıcıyı da çalıştırır.
    """
    from agentnexus.approvals import REVIEW_MARKER, review_binding
    from agentnexus.tasks import TaskStore
    import time
    task = task or TaskStore(project).load().get("T-0001")
    ev = next(e for e in reversed(task.evidence) if e.get("reviewer") == reviewer)
    assert ev.get("fingerprint"), "fixture must include the content actually reviewed"
    ev["session"] = ev.get("session") or SESSION
    when = datetime.fromisoformat(ev["at"])
    base = home / ".claude/projects/-proj" / ev["session"] / "subagents"
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"agent-{reviewer}-{time.time_ns()}.jsonl"
    path.with_suffix(".meta.json").write_text(json.dumps({"agentType": "nexus-" + reviewer}), encoding="utf-8")
    body = f"VERDICT: {ev['verdict']}\nFixture findings reviewed.\n" + REVIEW_MARKER + json.dumps(review_binding(task, ev, project))
    path.write_text(json.dumps({"type": "assistant", "sessionId": ev["session"], "cwd": str(project),
                               "timestamp": ev["at"], "message": {"id": "msg-review", "model": "claude-sonnet-5-5",
                               "content": [{"type": "text", "text": body}]}}) + "\n", encoding="utf-8")
    if authenticate:
        assert verify_task_approvals(task, project, home / ".claude/projects", when) >= 1
    return path


@pytest.fixture
def proj(project, monkeypatch, isolated_home):
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    run("init", "--project-dir", project)
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    run("task", "add", "core schema", "--priority", "critical", "--no-tests", "--agent", "developer",
        "--project-dir", project)
    run("task", "start", "T-0001", "--project-dir", project)
    run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve", "--project-dir", project)
    write_review_report(isolated_home, project)
    assert run("task", "verify-approval", "T-0001", "--project-dir", project) == 0
    return project


def mark_guards(project, session=SESSION, agent_type="nexus-developer"):
    """Koruyucu hook'un bu oturumda çalıştığının izini bırakır (Claude Code'un yapacağı çağrı)."""
    import io
    import sys
    payload = json.dumps({"cwd": str(project), "session_id": session, "agent_type": agent_type,
                          "tool_input": {"file_path": ".agentnexus/memory/progress.md"}})
    old = sys.stdin
    sys.stdin = io.StringIO(payload)
    try:
        assert main(["hook", "guard-write"]) == 0
    finally:
        sys.stdin = old


def approve_as_orchestrator(project):
    assert run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve",
               "--project-dir", project) == 0


def approval_gate(capsys, project):
    _, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", project, "--json")
    return next(g for g in data["gates"] if g["gate"] == "approval")


# --- doğrulanmamış onay sessizce geçemez --------------------------------------

def test_unverified_orchestrator_approval_does_not_pass(proj, capsys):
    """D3: yapılandırılmış model fable olsa bile transcript kanıtı yoksa kapı geçilmez."""
    approve_as_orchestrator(proj)
    gate = approval_gate(capsys, proj)
    assert gate["status"] == "fail" and "unverified" in gate["detail"] and "task approve" in gate["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 3
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", proj, "--json")
    ev = task["evidence"][-1]
    assert ev["configured_model"] == "fable" and ev["verified_runtime_model"] is None
    assert ev["verification_source"] is None and ev["task_id"] == "T-0001" and ev["session"] == SESSION


def test_verified_fable_approval_passes_and_records_all_fields(proj, capsys, isolated_home):
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj)
    mark_guards(proj)
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", proj, "--json")
    ev = next(e for e in task["evidence"] if e.get("reviewer") == "orchestrator")
    assert ev["configured_model"] == "fable"                 # yapılandırılmış
    assert ev["verified_runtime_model"] == "claude-fable-5-2"  # doğrulanmış çalışma modeli
    assert ev["verification_source"] == "claude-code-transcript"
    assert ev["verified_at"] and ev["issuer_agent_type"] == "nexus-orchestrator"
    assert ev["task_id"] == "T-0001" and ev["reviewer"] == "orchestrator"


def test_configured_fable_but_runtime_sonnet_is_rejected(proj, capsys, isolated_home):
    """Yapılandırma fable diyor, gerçekte sonnet çalışmış (ör. yedek zinciri): reddedilir."""
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj, model="claude-sonnet-5-5")
    gate = approval_gate(capsys, proj)
    assert gate["status"] == "fail" and "restricted fallback model (claude-sonnet-5-5, verified)" in gate["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 3


def test_opus_fallback_approval_is_accepted(proj, capsys, isolated_home):
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj, model="claude-opus-5-5")
    gate = approval_gate(capsys, proj)
    assert gate["status"] == "pass" and "claude-opus-5-5" in gate["detail"] and "configured fable" in gate["detail"]


def test_another_agent_claiming_to_be_the_orchestrator_is_rejected(proj, capsys, isolated_home):
    """Opus üzerinde çalışan başka bir ajan `--reviewer orchestrator` yazarsa kimlik tutmaz."""
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj, model="claude-opus-5-5", agent_type="nexus-architect")
    gate = approval_gate(capsys, proj)
    assert gate["status"] == "fail" and "issued by 'nexus-architect'" in gate["detail"]


def test_main_session_orchestrator_is_accepted(proj, capsys, isolated_home):
    """`claude --agent nexus-orchestrator`: onay ana oturumdan gelir."""
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj, main_session=True)
    assert approval_gate(capsys, proj)["status"] == "pass"


def test_verify_approval_command_reports_state(proj, capsys, isolated_home):
    approve_as_orchestrator(proj)
    _, data = out_json(capsys, "task", "verify-approval", "T-0001", "--project-dir", proj, "--json")
    assert data["verified_now"] == 0 and data["approvals"][0]["verified_runtime_model"] is None
    write_transcript(isolated_home, proj)
    _, data = out_json(capsys, "task", "verify-approval", "T-0001", "--project-dir", proj, "--json")
    assert data["verified_now"] == 1 and data["approvals"][0]["verified_runtime_model"] == "claude-fable-5-2"


def test_gates_command_verifies_only_in_memory(proj, capsys, isolated_home):
    approve_as_orchestrator(proj)
    write_transcript(isolated_home, proj)
    before = state_file(proj, "tasks.json").read_bytes()
    assert approval_gate(capsys, proj)["status"] == "pass"
    assert state_file(proj, "tasks.json").read_bytes() == before  # salt-okunur komut yazmaz


def test_explicit_opt_out_is_visible_not_silent(proj, capsys):
    cfg = proj / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"require_verified_approval": False}
    cfg.write_text(json.dumps(data), encoding="utf-8")
    approve_as_orchestrator(proj)
    gate = approval_gate(capsys, proj)
    assert gate["status"] == "pass" and "NOT verified" in gate["detail"]


# --- eşleştirme kuralları -----------------------------------------------------

@pytest.mark.parametrize("command,expected", [
    ("agentnexus task review T-0001 --reviewer orchestrator --verdict approve", True),
    ("agentnexus task review --project-dir /p T-0001 --reviewer nexus-orchestrator --verdict approve", True),
    ("cd /p && agentnexus task review T-0001 --reviewer=orchestrator --verdict=approve --summary ok", True),
    ("agentnexus task review T-0002 --reviewer orchestrator --verdict approve", False),       # başka görev
    ("agentnexus task review T-00011 --reviewer orchestrator --verdict approve", False),      # önek benzerliği
    ("agentnexus task review T-0001 --reviewer reviewer --verdict approve", False),           # başka kimlik
    ("agentnexus task review T-0001 --reviewer orchestrator --verdict changes-requested", False),
    ("echo agentnexus task review T-0002 --reviewer orchestrator --verdict approve; "
     "agentnexus task show T-0001", False),                                                    # parçalar ayrı
    ("agentnexus task show T-0001", False),
])
def test_command_matching(tmp_path, command, expected):
    project = tmp_path / "p"
    project.mkdir()
    import shlex
    command = command.replace("/p", shlex.quote(str(project)))
    write_transcript(tmp_path, project, command=command, when=T0)
    found = find_issuer(SESSION, tmp_path / ".claude" / "projects", project, "T-0001", "approve",
                        (T0 + timedelta(seconds=2)).isoformat())
    assert (found is not None) is expected


def test_time_window_and_project_binding(tmp_path):
    project, other = tmp_path / "p", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    projects = tmp_path / ".claude" / "projects"
    write_transcript(tmp_path, project, when=T0)
    at = lambda **kw: (T0 + timedelta(**kw)).isoformat()  # noqa: E731
    assert find_issuer(SESSION, projects, project, "T-0001", "approve", at(seconds=5))
    assert find_issuer(SESSION, projects, project, "T-0001", "approve", at(hours=2)) is None      # çok eski komut
    assert find_issuer(SESSION, projects, project, "T-0001", "approve", at(minutes=-5)) is None   # komut kayıttan sonra
    assert find_issuer(SESSION, projects, other, "T-0001", "approve", at(seconds=5)) is None      # başka proje
    assert find_issuer("../../etc", projects, project, "T-0001", "approve", at(seconds=5)) is None
    assert find_issuer("bbbbbbbb-0000-0000-0000-000000000000", projects, project, "T-0001", "approve",
                       at(seconds=5)) is None


def test_latest_matching_command_wins_and_garbage_is_skipped(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    path = write_transcript(tmp_path, project, model="claude-sonnet-5-5", when=T0)
    with open(path, "a") as handle:
        handle.write("not json\n[1, 2]\n" + json.dumps({"type": "assistant", "message": "x"}) + "\n")
    write_transcript(tmp_path, project, model="claude-fable-5-2", when=T0 + timedelta(seconds=30), agent_id="orch2")
    found = find_issuer(SESSION, tmp_path / ".claude" / "projects", project, "T-0001", "approve",
                        (T0 + timedelta(seconds=40)).isoformat())
    assert found["model"] == "claude-fable-5-2"


def test_synthetic_model_is_not_accepted(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    write_transcript(tmp_path, project, model="<synthetic>", when=T0)
    assert find_issuer(SESSION, tmp_path / ".claude" / "projects", project, "T-0001", "approve",
                       (T0 + timedelta(seconds=2)).isoformat()) is None


def test_approval_without_session_cannot_be_verified(tmp_path):
    b = Board()
    b.add("x", now=T0, priority="critical", requires_tests=False)
    b.start("T-0001", session=None, now=T0)
    b.record_review("T-0001", reviewer="orchestrator", verdict="approve", summary="", now=T0,
                    orchestrator_model="fable", session=None)
    assert verify_task_approvals(b.get("T-0001"), tmp_path, tmp_path, T0) == 0
    result = next(r for r in gates.evaluate(b.get("T-0001"), DEFAULT) if r.gate == "approval")
    assert result.status == gates.FAIL


def test_correction_after_verified_approval_invalidates_it(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    b = Board()
    b.add("x", now=T0, priority="critical", requires_tests=False)
    b.start("T-0001", session=SESSION, now=T0)
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=T0 + timedelta(seconds=1))
    b.record_review("T-0001", reviewer="orchestrator", verdict="approve", summary="", orchestrator_model="fable",
                    session=SESSION, now=T0 + timedelta(seconds=5))
    write_transcript(tmp_path, project, when=T0 + timedelta(seconds=4))
    assert verify_task_approvals(b.get("T-0001"), project, tmp_path / ".claude" / "projects", T0) == 1
    b.attempt("T-0001", agent="debugger", note="rewrite", max_attempts=3, session=SESSION,
              now=T0 + timedelta(seconds=9))
    result = {r.gate: r for r in gates.evaluate(b.get("T-0001"), DEFAULT)}
    # Düzeltme yeni bir tur başlatır: önceki turun onayı artık sayılmaz.
    assert result["approval"].status == gates.FAIL and "no longer count" in result["approval"].detail


# --- kullanıcı onayı: yalnız etkileşimli terminal -------------------------------

def test_agent_cannot_record_user_approval(proj, capsys):
    capsys.readouterr()
    assert run("task", "review", "T-0001", "--reviewer", "user", "--verdict", "approve", "--project-dir", proj) == 1
    assert "task approve" in capsys.readouterr().err


def test_task_approve_refuses_non_interactive(proj, capsys):
    capsys.readouterr()
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 1  # pytest: tty yok
    assert "your own terminal" in capsys.readouterr().err


@pytest.mark.parametrize("var", ["CLAUDECODE", "CLAUDE_CODE_SESSION_ID"])
def test_task_approve_refuses_inside_claude_code_even_with_a_tty(proj, capsys, monkeypatch, var):
    """Bir ajan sözde-terminal (ör. `script`) açsa bile Claude Code ortamında reddedilir."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setenv(var, "1")
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 1


def test_task_approve_requires_typing_the_task_id(proj, capsys, monkeypatch):
    monkeypatch.setattr("agentnexus.cli_tasks._is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert run("task", "approve", "T-0001", "--project-dir", proj) == 1
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 3
    monkeypatch.setattr("builtins.input", lambda prompt="": "T-0001")
    assert run("task", "approve", "T-0001", "--project-dir", proj, "--summary", "checked the schema") == 0
    capsys.readouterr()
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0
    _, task = out_json(capsys, "task", "show", "T-0001", "--project-dir", proj, "--json")
    ev = task["evidence"][-1]
    assert ev["reviewer"] == "user" and ev["verification_source"] == "interactive-tty" and ev["verified_at"]


def test_hand_edited_user_approval_without_confirmation_fails_the_gate():
    b = Board()
    b.add("x", now=T0, priority="critical", requires_tests=False)
    b.start("T-0001", session="s", now=T0)
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=T0 + timedelta(seconds=1))
    b.get("T-0001").evidence.append({"id": "E-2", "kind": "review", "reviewer": "user", "verdict": "approve",
                                     "at": (T0 + timedelta(seconds=2)).isoformat(), "source": "reported",
                                     "epoch": b.get("T-0001").epoch, "fingerprint": "fixture-content"})
    result = next(r for r in gates.evaluate(b.get("T-0001"), DEFAULT, "fixture-content") if r.gate == "approval")
    assert result.status == gates.FAIL and "interactively" in result.detail


def test_board_rejects_unconfirmed_user_review():
    b = Board()
    b.add("x", now=T0)
    b.start("T-0001", session="s", now=T0)
    with pytest.raises(TaskError, match="interactively"):
        b.record_review("T-0001", reviewer="user", verdict="approve", summary="", now=T0)


# --- Claude Desktop: zincirlenmiş onay komutları, arka plan alt ajanı, Fable sürümleri -----------
# Gerçek bir Desktop oturumundan (macOS, 2026-11-27) alınan yapı: orkestratör arka plan alt ajanı
# olarak `claude-fable-5-1` ile çalıştı ve inceleyici, güvenlik ve kendi kararını TEK Bash çağrısında
# zincirledi. Eski doğrulama araç çağrısını tek kayda bağladığı için orkestratör onayı UNVERIFIED kaldı.

CHAINED = ('agentnexus task review T-0001 --reviewer nexus-reviewer --verdict approve --summary "F-5 çözüldü; kalan: info" ; '
           'agentnexus task review T-0001 --reviewer nexus-security --verdict approve --summary "round DoS çözüldü" ; '
           'agentnexus task finding T-0001 --severity info --summary "** zinciri derinlik sayacına girmiyor" ; '
           'agentnexus task review T-0001 --reviewer orchestrator --verdict approve --summary "Çekirdek motor onaylandı"')


def desktop_transcript(home, project, *, model="claude-fable-5-1", command=CHAINED, when=None, agent_id="aea79573ae23ba4eb"):
    """Desktop'ın yazdığı biçimde arka plan alt ajanı dökümü (ek alanlar ve meta dahil)."""
    sub = home / ".claude" / "projects" / "-Users-x-Library-Application-Support-Claude-scratch" / SESSION / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    when = when or datetime.now(timezone.utc)
    line = {"type": "assistant", "cwd": str(project), "sessionId": SESSION, "agentId": agent_id, "isSidechain": True,
            "entrypoint": "claude-desktop", "userType": "external", "requestedModel": "fable", "effort": {"level": "medium"},
            "timestamp": when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "message": {"id": "msg_d1", "model": model, "role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_01FVqzegh1bXiWUzUxsNfR6m", "name": "Bash",
                 "input": {"command": command, "description": "record verdicts"}}]}}
    (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps({
        "agentType": "nexus-orchestrator", "launchedWithDefaults": True, "toolUseId": "toolu_01PHkv", "spawnDepth": 1,
        "requestShape": "background", "requestNonInteractive": True, "finished": True}), encoding="utf-8")
    path = sub / f"agent-{agent_id}.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "user", "cwd": str(project), "message": {"role": "user", "content": "go"}}) + "\n")
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    return path


def record_chain(project, home):
    for reviewer in ("nexus-security", "orchestrator"):
        assert run("task", "review", "T-0001", "--reviewer", reviewer, "--verdict", "approve", "--project-dir", project) == 0
    write_review_report(home, project, reviewer="security")


def test_desktop_chained_approval_is_verified_per_command(proj, isolated_home, capsys):
    """P0: zincirlenmiş tek çağrıdaki orkestratör onayı, Fable 5.1 arka plan alt ajanından doğrulanır."""
    desktop_transcript(isolated_home, proj)
    record_chain(proj, isolated_home)
    mark_guards(proj)
    code, data = out_json(capsys, "task", "verify-approval", "T-0001", "--project-dir", proj, "--json")
    assert code == 0 and data["verified_now"] == 3                 # inceleyici, güvenlik ve orkestratör: üç ayrı komut
    approval = data["approvals"][-1]
    assert approval["verified_runtime_model"] == "claude-fable-5-1" and approval["issuer_agent_type"] == "nexus-orchestrator"
    assert approval["issuer_tool_use_id"].endswith("toolu_01FVqzegh1bXiWUzUxsNfR6m#3")   # çağrıdaki 4. komut
    task = json.loads(state_file(proj, "tasks.json").read_text(encoding="utf-8"))["tasks"][0]
    bound = [e["issuer_tool_use_id"].rsplit("#", 1)[1] for e in task["evidence"] if e["kind"] == "review"]
    assert bound == ["0", "1", "3"]                                # her kayıt kendi komutuna bağlı
    assert run("task", "complete", "T-0001", "--project-dir", proj) == 0   # terminal onayı gerekmeden tamamlanır
    assert "claude-fable-5-1" in capsys.readouterr().out


@pytest.mark.parametrize("model,ok", [("claude-fable-5-1", True), ("claude-fable-5-2", True), ("claude-fable-6", True),
                                      ("claude-opus-5-5", True), ("claude-sonnet-5-5", False),
                                      ("claude-fablex-1", False), ("fable", True), ("<synthetic>", False)])
def test_runtime_model_variants_are_judged_by_the_verified_identity(proj, isolated_home, capsys, model, ok):
    """Gerçek Fable sürümleri kabul edilir; Fable'a benzeyen uydurma adlar ve kısıtlı modeller edilmez."""
    desktop_transcript(isolated_home, proj, model=model)
    record_chain(proj, isolated_home)
    mark_guards(proj)
    code, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", proj, "--json")
    approval = next(g for g in data["gates"] if g["gate"] == "approval")
    assert (approval["status"] == "pass") is ok, approval


def test_one_chained_command_cannot_verify_two_records(proj, isolated_home, capsys):
    """Tekrar oynatma: çağrıda TEK orkestratör onay komutu varsa ikinci bir onay kaydı doğrulanmaz."""
    desktop_transcript(isolated_home, proj)
    record_chain(proj, isolated_home)
    assert run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--summary",
               "second record, no second command", "--project-dir", proj) == 0
    code, data = out_json(capsys, "task", "verify-approval", "T-0001", "--project-dir", proj, "--json")
    orchestrator = data["approvals"]
    assert [bool(e["verified_runtime_model"]) for e in orchestrator] == [True, False]
    mark_guards(proj)
    code, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", proj, "--json")
    approval = next(g for g in data["gates"] if g["gate"] == "approval")
    assert approval["status"] == "fail" and "unverified" in approval["detail"]   # en son kayıt doğrulanmamış


def test_configured_fable_alone_never_passes_the_gate(proj, isolated_home, capsys):
    """Yapılandırılmış model Fable olsa da, onay komutu dökümde yoksa kapı geçilmez."""
    record_chain(proj, isolated_home)                               # orkestratör dökümü yok
    mark_guards(proj)
    code, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", proj, "--json")
    approval = next(g for g in data["gates"] if g["gate"] == "approval")
    assert approval["status"] == "fail" and "unverified" in approval["detail"]


def test_records_verified_by_an_older_version_keep_blocking_replay(proj, isolated_home):
    """Eski biçimli kimlik (`dosya:çağrı`, sıra numarasız) taşıyan kayıt, aynı komutun yeniden kullanılmasını önler."""
    path = desktop_transcript(isolated_home, proj, command="agentnexus task review T-0001 --reviewer orchestrator "
                                                           "--verdict approve --summary once")
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", proj)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", proj)
    snapshot = state_file(proj, "tasks.json")
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    first = [e for e in data["tasks"][0]["evidence"] if e.get("reviewer") == "orchestrator"][0]
    first.update({"issuer_tool_use_id": f"{path.name}:toolu_01FVqzegh1bXiWUzUxsNfR6m", "issuer_agent_type": "nexus-orchestrator",
                  "verified_runtime_model": "claude-fable-5-1", "verification_source": "claude-code-transcript"})
    snapshot.write_text(json.dumps(data), encoding="utf-8")
    assert run("task", "verify-approval", "T-0001", "--project-dir", proj) == 0
    task = json.loads(snapshot.read_text(encoding="utf-8"))["tasks"][0]
    second = [e for e in task["evidence"] if e.get("reviewer") == "orchestrator"][1]
    assert second.get("verified_runtime_model") is None             # tek komut ikinci kaydı doğrulamadı
