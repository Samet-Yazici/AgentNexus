"""Güvenilirlik (v0.2.1): gözlemlenebilirlik, yedek geçişi, doğrulama süreci.

İlke: ölçülemeyen değer "bilinmiyor/yok" olarak kalır; ayrıştırma güvenle başarısız olur.
"""

import io
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from agentnexus.cli import main
from agentnexus.memory import init_project
from agentnexus.metrics import import_session, load_events, parse_transcript, summarize
from agentnexus.verify import VerifyError, redact, run_verification

from conftest import parse_frontmatter, state_file

PY = sys.executable


def run(*args):
    return main([str(a) for a in args])


def out_json(capsys, *args):
    capsys.readouterr()
    code = run(*args)
    return code, json.loads(capsys.readouterr().out)


def make_agent(session_dir, agent_id, cwd, *, agent_type="nexus-developer", finished=True, lines=None,
               meta_raw=None):
    sub = session_dir / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    default = [{"type": "assistant", "cwd": str(cwd), "timestamp": "2026-11-27T10:00:00Z",
                "message": {"id": f"m-{agent_id}", "model": "claude-sonnet-5-5",
                            "usage": {"input_tokens": 5, "output_tokens": 7}}}]
    body = "\n".join(x if isinstance(x, str) else json.dumps(x) for x in (lines if lines is not None else default))
    (sub / f"agent-{agent_id}.jsonl").write_text(body + "\n", encoding="utf-8")
    if meta_raw is not None:
        (sub / f"agent-{agent_id}.meta.json").write_text(meta_raw, encoding="utf-8")
    elif finished is not None:
        (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps({"agentType": agent_type, "finished": finished}), encoding="utf-8")
    return sub / f"agent-{agent_id}.jsonl"


@pytest.fixture
def proj(project, monkeypatch, isolated_home):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s")
    run("init", "--project-dir", project)
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    return project


# --- transcript ayrıştırma güvenle başarısız olur -------------------------------

@pytest.mark.parametrize("lines", [
    [],                                                        # boş dosya
    ["", "   ", "not json", "{", "[1,2,3]", "null", "42", '"text"'],
    [{"type": "assistant"}],                                   # message yok
    [{"type": "assistant", "message": "string"}],
    [{"type": "assistant", "message": {"usage": "lots", "model": 5}}],
    [{"type": "assistant", "message": {"usage": {"input_tokens": "12", "output_tokens": None}}}],
    [{"type": "assistant", "message": {"usage": {"input_tokens": -5, "output_tokens": 10**30}}}],
    [{"type": "assistant", "timestamp": 12345, "message": {"model": ["x"], "usage": {"input_tokens": True}}}],
    [{"type": "assistant", "timestamp": "yesterday", "message": {"model": "<synthetic>"}}],
])
def test_malformed_transcripts_yield_unknown_not_numbers(tmp_path, lines):
    path = make_agent(tmp_path / "s", "x", tmp_path, lines=lines)
    parsed = parse_transcript(path)
    assert parsed["tokens"] is None            # uydurma sıfır yok
    assert parsed["runtime_models"] == []
    assert parsed["duration_s"] is None


def test_binary_garbage_and_invalid_utf8_do_not_crash(tmp_path):
    path = make_agent(tmp_path / "s", "x", tmp_path)
    with open(path, "ab") as handle:
        handle.write(b"\xff\xfe\x00\x01 garbage \x80\n" + os.urandom(256) + b"\n")
    parsed = parse_transcript(path)
    assert parsed["tokens"] == {"input_tokens": 5, "output_tokens": 7, "cache_creation_input_tokens": 0,
                                "cache_read_input_tokens": 0}


def test_future_format_change_keeps_known_fields_and_ignores_the_rest(tmp_path):
    lines = [{"type": "assistant", "cwd": str(tmp_path), "timestamp": "2026-11-27T10:00:00Z", "newField": {"a": 1},
              "message": {"id": "m1", "model": "claude-fable-5-2", "extra": [1, 2],
                          "usage": {"input_tokens": 3, "output_tokens": 4, "brand_new_counter": 99,
                                    "cache_creation": {"nested": 1}}}},
             {"type": "assistant_v2", "message": {"usage": {"input_tokens": 1000}}}]   # bilinmeyen tür: sayılmaz
    parsed = parse_transcript(make_agent(tmp_path / "s", "x", tmp_path, lines=lines))
    assert parsed["tokens"]["input_tokens"] == 3 and parsed["tokens"]["output_tokens"] == 4
    assert "brand_new_counter" not in parsed["tokens"] and parsed["runtime_models"] == ["claude-fable-5-2"]


def test_model_list_is_bounded(tmp_path):
    lines = [{"type": "assistant", "cwd": str(tmp_path), "message": {"id": f"m{i}", "model": f"claude-x-{i}"}}
             for i in range(50)]
    assert len(parse_transcript(make_agent(tmp_path / "s", "x", tmp_path, lines=lines))["runtime_models"]) == 8


# --- içe aktarma: eksik, bozuk, yarım, eşzamanlı ----------------------------------

def test_missing_and_corrupt_meta_files(proj, tmp_path):
    session = tmp_path / "sess"
    make_agent(session, "nometa", proj, finished=None)                 # meta yok: tür bilinmiyor → alınmaz
    make_agent(session, "badmeta", proj, meta_raw="{not json")
    make_agent(session, "listmeta", proj, meta_raw="[1,2]")
    make_agent(session, "good", proj)
    entries = import_session(proj, session)
    assert [e["agent_id"] for e in entries] == ["good"]
    everything = import_session(proj, session, include_all=True)
    assert sorted(e["agent_id"] for e in everything) == ["badmeta", "listmeta", "nometa"]
    assert all(e["agent"] is None and e["partial"] is True for e in everything)   # tür: bilinmiyor


def test_interrupted_session_is_not_imported_as_complete(proj, tmp_path, capsys):
    session = tmp_path / "projects" / "-p" / "11111111-2222-3333-4444-555555555555"
    make_agent(session, "killed", proj, finished=False)
    make_agent(session, "done", proj, finished=True)
    assert [e["agent_id"] for e in import_session(proj, session, only_finished=True)] == ["done"]
    assert import_session(proj, session) == []                          # elle içe alma da yarımı atlar
    code, data = out_json(capsys, "metrics", "import-session", "--session-dir", session, "--project-dir", proj,
                          "--include-unfinished", "--json")
    assert [e["agent_id"] for e in data["imported"]] == ["killed"] and data["imported"][0]["partial"] is True
    killed = next(e for e in load_events(proj)[0] if e.get("agent_id") == "killed")
    assert killed["partial"] is True


def test_missing_transcript_directory_and_file(proj, tmp_path, monkeypatch):
    def hook(payload):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        return main(["hook", "post-agent"])

    assert hook({"tool_name": "Agent", "cwd": str(proj), "transcript_path": str(tmp_path / "gone.jsonl")}) == 0
    assert hook({"hook_event_name": "Stop", "cwd": str(proj), "transcript_path": 12345}) == 0
    assert hook({"hook_event_name": "Stop", "cwd": str(tmp_path / "nowhere"), "transcript_path": "/x.jsonl"}) == 0
    assert not any(e["event"] == "agent_invocation" for e in load_events(proj)[0])


def test_concurrent_hooks_do_not_duplicate_invocations(proj, tmp_path):
    """PostToolUse ve Stop aynı anda çalışırsa aynı alt ajan iki kez kaydedilmemeli."""
    session = tmp_path / "projects" / "-p" / "sess"
    for i in range(6):
        make_agent(session, f"a{i}", proj)
    transcript = session.with_suffix(".jsonl")
    transcript.write_text("", encoding="utf-8")
    payload = json.dumps({"hook_event_name": "Stop", "cwd": str(proj), "transcript_path": str(transcript)})
    procs = [subprocess.Popen([PY, "-m", "agentnexus", "hook", "post-agent"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(8)]
    for p in procs:
        p.stdin.write(payload.encode())
        p.stdin.close()
    assert all(p.wait(timeout=60) == 0 for p in procs)
    ids = [e["agent_id"] for e in load_events(proj)[0] if e["event"] == "agent_invocation"]
    assert sorted(ids) == [f"a{i}" for i in range(6)]


def test_summary_tolerates_duplicate_and_unreadable_lines(proj, capsys):
    path = state_file(proj, "metrics.jsonl")
    row = {"at": "2026-11-27T10:00:00+00:00", "event": "agent_invocation", "source": "claude-code-transcript",
           "agent": "nexus-developer", "agent_id": "dup", "runtime_models": ["claude-sonnet-5-5"],
           "tokens": {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 0}}
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n{broken\n\n[1]\n", encoding="utf-8")
    events, bad = load_events(proj)
    assert bad == 2
    s = summarize(events, {})
    assert s["agents"]["nexus-developer"]["invocations"] == 1
    assert s["agents"]["nexus-developer"]["tokens"]["output_tokens"] == 2
    code, data = out_json(capsys, "metrics", "summary", "--project-dir", proj, "--json")
    assert data["unreadable_lines"] == 2


def test_failure_signals_are_recorded_and_reported(proj, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(proj), "session_id": "s1"})))
    assert main(["hook", "stop-failure", "rate_limit"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("garbage"))
    assert main(["hook", "stop-failure", "rate_limit"]) == 0            # bozuk girdi: sessizce yok say
    transcript = tmp_path / "s.jsonl"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "tool_name": "Agent", "cwd": str(proj), "transcript_path": str(transcript), "session_id": "s1",
        "tool_response": {"agentType": "nexus-orchestrator", "resolvedModel": "claude-fable-5-2",
                          "content": [{"type": "text", "text": "Agent terminated early due to an API error"}]}})))
    assert main(["hook", "post-agent"]) == 0
    code, data = out_json(capsys, "orchestrator", "status", "--project-dir", proj, "--json")
    kinds = [(f["event"], f["category"]) for f in data["recent_failures"]]
    assert kinds == [("api_failure", "rate_limit"), ("agent_failure", "api_error")]
    assert data["quota"]["available"] is False and data["quota"]["value"] is None   # kota hâlâ "bilinmiyor"
    capsys.readouterr()
    run("orchestrator", "status", "--project-dir", proj)
    out = capsys.readouterr().out
    assert "A usage limit was hit" in out and "orchestrator fallback" in out and "Remaining quota: unknown" in out


def test_entry_skill_declares_documented_stop_failure_matchers():
    from agentnexus.profiles import resolve_models
    from agentnexus.providers.claude_code import ClaudeCodeAdapter
    front = next(a.content for a in ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
                 if a.relpath == "skills/nexus/SKILL.md").split("\n---\n", 1)[0]
    assert "  StopFailure:" in front and 'matcher: "rate_limit"' in front
    assert "agentnexus hook stop-failure rate_limit" in front and "overloaded" not in front


# --- yedek geçişi: bellek ve tamamlanan işler korunur ------------------------------

def _orch_model(project):
    return parse_frontmatter((project / ".claude" / "agents" / "nexus-orchestrator.md").read_text(encoding="utf-8"))["model"]


def test_fallback_chain_and_restore(proj, capsys):
    assert _orch_model(proj) == "fable"
    assert run("orchestrator", "fallback", "--project-dir", proj, "--reason", "fable limit") == 0
    assert _orch_model(proj) == "opus"
    assert run("orchestrator", "fallback", "--project-dir", proj) == 0
    assert _orch_model(proj) == "sonnet"
    capsys.readouterr()
    assert run("orchestrator", "fallback", "--project-dir", proj) == 1          # zincirin sonu
    assert "last fallback" in capsys.readouterr().err and _orch_model(proj) == "sonnet"
    assert run("orchestrator", "restore", "--project-dir", proj) == 0
    assert _orch_model(proj) == "fable"
    capsys.readouterr()
    assert run("orchestrator", "restore", "--project-dir", proj) == 0
    assert "nothing to change" in capsys.readouterr().out


def test_fallback_never_loses_memory_or_reruns_completed_tasks(proj, capsys):
    p = str(proj)
    run("task", "add", "done", "--no-tests", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "complete", "T-0001", "--project-dir", p)
    run("task", "add", "next", "--no-tests", "--depends", "T-0001", "--project-dir", p)
    (proj / ".agentnexus" / "memory" / "decisions.md").write_text("# Decisions\n\n## 2026-11-27 — keep\n", encoding="utf-8")
    keep = {rel: (proj / ".agentnexus" / rel).read_bytes()
            for rel in ("config.json", "memory/decisions.md", "memory/progress.md", "memory/task-board.md")}
    state_before = {name: state_file(proj, name).read_bytes() for name in ("tasks.json", "journal.jsonl")}
    assert run("orchestrator", "fallback", "--project-dir", p) == 0
    assert run("orchestrator", "restore", "--project-dir", p) == 0
    for rel, content in keep.items():
        assert (proj / ".agentnexus" / rel).read_bytes() == content, rel
    for name, content in state_before.items():
        assert state_file(proj, name).read_bytes() == content, name
    assert run("task", "start", "T-0001", "--project-dir", p) == 1              # tamamlanan tekrar başlamaz
    _, data = out_json(capsys, "task", "next", "--project-dir", p, "--json")
    assert [t["id"] for t in data["tasks"]] == ["T-0002"]                        # kaldığı yerden devam


def test_fallback_refused_while_tasks_are_active(proj):
    p = str(proj)
    run("task", "add", "wip", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    assert run("orchestrator", "fallback", "--project-dir", p) == 8
    assert _orch_model(proj) == "fable"


def test_fallback_approvals_are_listed_for_re_examination(proj, capsys, isolated_home):
    from test_approvals import SESSION, write_transcript
    p = str(proj)
    run("task", "add", "critical", "--priority", "critical", "--no-tests", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p, "--session", SESSION)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", p,
        "--session", SESSION)
    write_transcript(isolated_home, proj, model="claude-opus-5-5")
    run("task", "verify-approval", "T-0001", "--project-dir", p)
    _, data = out_json(capsys, "orchestrator", "status", "--project-dir", p, "--json")
    assert data["approvals_by_fallback_model"] == [
        {"task": "T-0001", "evidence": "E-1", "runtime_model": "claude-opus-5-5",
         "at": data["approvals_by_fallback_model"][0]["at"]}]


# --- doğrulama süreci --------------------------------------------------------------

# Sahte örnekler parçalardan birleştirilir: depoda gerçek bir anahtar kalıbına
# birebir uyan dize bulunmasın (gizli bilgi tarayıcıları yanlış alarm vermesin).
_SK = "sk" + "-" + "abcdefghijklmnopqrstuvwxyz123456"
_GH = "gh" + "p_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_AWS = "AK" + "IA" + "IOSFODNN7EXAMPLE"
_PEM = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END RSA " + "PRIVATE KEY-----"
_JWT = "ey" + "JhbGciOiJIUzI1NiJ9." + "ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
_DBURL = "postgres://admin:" + "s3cr3tpw" + "@db.internal"


@pytest.mark.parametrize("text,leaked", [
    ("OPENAI_API_KEY=" + _SK, _SK[:19]),
    ("export token: " + _GH, _GH[:12]),
    ("aws " + _AWS + " used", _AWS),
    ("Authorization: Bearer abcdef1234567890abcdef", "abcdef1234567890"),
    ('db_password = "hunter2-very-secret"', "hunter2"),
    ("connecting to " + _DBURL + ":5432/app", "s3cr3tpw"),
    (_PEM, "MIIEvQIBADANBg"),
    ("jwt " + _JWT, "SflKxwRJSMeKKF2QT4"),
])
def test_secrets_are_redacted_from_stored_output(text, leaked):
    assert leaked not in redact(text) and "REDACTED" in redact(text)


def test_ordinary_test_output_is_not_mangled():
    text = "FAILED tests/test_a.py::test_token_parser - AssertionError: expected 3 tokens\n2 failed, 5 passed"
    assert redact(text) == text


def test_verify_evidence_does_not_store_secrets(proj, capsys):
    p = str(proj)
    run("task", "add", "x", "--project-dir", p)
    run("task", "start", "T-0001", "--project-dir", p)
    run("task", "verify", "T-0001", "--project-dir", p, "--", PY, "-c",
        "print('API_KEY=' + 'sk' + '-live-0123456789abcdefghij'); print('1 passed')")
    stored = state_file(proj, "tasks.json").read_text(encoding="utf-8")
    assert ("sk" + "-live-0123456789abcdefghij") not in stored.split('"tail"')[1]


@pytest.mark.skipif(os.name == "nt", reason="process-group signalling is checked on POSIX")
def test_verify_timeout_terminates_the_whole_process_tree(tmp_path):
    marker = tmp_path / "grandchild-survived.txt"
    script = tmp_path / "spawn.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3); open(r\\'{marker}\\', \\'w\\').write(\\'x\\')'])\n"
        "time.sleep(30)\n", encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(VerifyError, match="timed out"):
        run_verification([PY, str(script)], tmp_path, timeout=1.0)
    assert time.monotonic() - started < 15
    time.sleep(4)
    assert not marker.exists(), "a grandchild process outlived the timeout"


def test_verify_decodes_utf8_output_regardless_of_locale(tmp_path, monkeypatch):
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    ev = run_verification([PY, "-c", "print('başarısız: şema ✓')"], tmp_path, timeout=30)
    assert ev["exit_code"] == 0 and "başarısız: şema ✓" in ev["tail"]


def test_cli_output_never_crashes_on_non_utf8_console(proj, monkeypatch):
    """Windows cp1252/cp1254 konsolu: ASCII dışı başlık yazdırılırken çökmek yerine kaçış kullanılır."""
    p = str(proj)
    run("task", "add", "Şema güncelle ✓", "--project-dir", p)
    env = dict(os.environ, PYTHONIOENCODING="ascii")
    out = subprocess.run([PY, "-m", "agentnexus", "task", "list", "--project-dir", p], capture_output=True, env=env)
    assert out.returncode == 0 and b"T-0001" in out.stdout
    out = subprocess.run([PY, "-m", "agentnexus", "task", "list", "--project-dir", p, "--json"],
                         capture_output=True, env=env)
    assert out.returncode == 0 and json.loads(out.stdout)["tasks"][0]["title"] == "Şema güncelle ✓"


def test_concurrent_task_commands_from_parallel_agents(proj):
    """Paralel ajanların eşzamanlı CLI çağrıları: kayıp güncelleme ve çift başlatma yok."""
    p = str(proj)
    for i in range(6):
        run("task", "add", f"t{i}", "--files", f"mod{i}", "--project-dir", p)
    results: dict[int, list[int]] = {}

    def start(i):
        codes = []
        for session in ("A", "B"):                                    # aynı görevi iki oturum kapmaya çalışır
            codes.append(subprocess.run([PY, "-m", "agentnexus", "task", "start", f"T-000{i + 1}",
                                         "--project-dir", p, "--session", session],
                                        capture_output=True).returncode)
        results[i] = codes

    threads = [threading.Thread(target=start, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(sorted(codes) == [0, 1] for codes in results.values()), results   # tam biri kazanır
    tasks = json.loads(state_file(proj, "tasks.json").read_text(encoding="utf-8"))["tasks"]
    assert [t["state"] for t in tasks] == ["running"] * 6
