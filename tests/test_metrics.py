"""Gözlemlenebilirlik: hiçbir metrik uydurulmaz; transcript yalnız sayılar için okunur."""

from conftest import state_file
import json

import pytest

from agentnexus.cli import main
from agentnexus.memory import init_project
from agentnexus.metrics import (
    MetricsError, find_session_dir, import_session, load_events, parse_transcript, record, summarize,
)


def _assistant(mid, model, inp, out, ts, cache_read=0):
    return {
        "type": "assistant", "timestamp": ts,
        "message": {"id": mid, "model": model, "role": "assistant",
                    "content": [{"type": "text", "text": "SECRET-CONTENT"}],
                    "usage": {"input_tokens": inp, "output_tokens": out,
                              "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 0}},
    }


def make_session(root, cwd, session_id="11111111-2222-3333-4444-555555555555"):
    """Gerçek transcript biçimine benzer oturum: her satırda çalışma dizini (cwd) bulunur."""
    sub = root / "projects" / "-tmp-proj" / session_id / "subagents"
    sub.mkdir(parents=True)
    cwd = str(cwd)
    lines = [
        {"type": "user", "timestamp": "2026-11-27T10:00:00.000Z", "message": {"content": "do it"}},
        _assistant("m1", "claude-sonnet-5-5", 10, 5, "2026-11-27T10:00:05.000Z", cache_read=100),
        # Aynı mesaj ikinci içerik bloğu için tekrar yazılır: iki kez sayılmamalı.
        _assistant("m1", "claude-sonnet-5-5", 10, 5, "2026-11-27T10:00:06.000Z", cache_read=100),
        _assistant("m2", "claude-sonnet-5-5", 20, 7, "2026-11-27T10:00:30.000Z"),
    ]
    for x in lines:
        x["cwd"] = cwd
    (sub / "agent-aaa.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    (sub / "agent-aaa.meta.json").write_text(json.dumps({"agentType": "nexus-developer"}), encoding="utf-8")
    (sub / "agent-bbb.jsonl").write_text(json.dumps(_assistant("x", "claude-haiku-5-5", 1, 1,
                                                                "2026-11-27T10:01:00.000Z") | {"cwd": cwd}) + "\n", encoding="utf-8")
    (sub / "agent-bbb.meta.json").write_text(json.dumps({"agentType": "general-purpose"}), encoding="utf-8")
    # Kullanımsız transcript: token bilgisi "yok" olarak kalmalı, sıfır sayılmamalı.
    (sub / "agent-ccc.jsonl").write_text(json.dumps({"type": "assistant", "cwd": cwd, "message": {"id": "z"}}) + "\n", encoding="utf-8")
    (sub / "agent-ccc.meta.json").write_text(json.dumps({"agentType": "nexus-reviewer"}), encoding="utf-8")
    return sub.parent


def test_parse_transcript_dedupes_messages_and_keeps_no_content(tmp_path):
    session = make_session(tmp_path, tmp_path)
    parsed = parse_transcript(session / "subagents" / "agent-aaa.jsonl")
    assert parsed["messages"] == 2
    assert parsed["runtime_models"] == ["claude-sonnet-5-5"]
    assert parsed["tokens"] == {"input_tokens": 30, "output_tokens": 12,
                                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 100}
    assert parsed["duration_s"] == 30.0 and parsed["unparsed_lines"] == 1
    assert parsed["cwds"] == [str(tmp_path)]
    assert "SECRET-CONTENT" not in json.dumps(parsed)


def test_missing_usage_is_null_not_zero(tmp_path):
    session = make_session(tmp_path, tmp_path)
    parsed = parse_transcript(session / "subagents" / "agent-ccc.jsonl")
    assert parsed["tokens"] is None and parsed["runtime_models"] == [] and parsed["duration_s"] is None


def test_import_session_only_nexus_agents_and_idempotent(project, tmp_path):
    init_project(project)
    session = make_session(tmp_path, project)
    entries = import_session(project, session, configured={"developer": "sonnet"})
    assert sorted(e["agent"] for e in entries) == ["nexus-developer", "nexus-reviewer"]
    dev = next(e for e in entries if e["agent"] == "nexus-developer")
    assert dev["configured_model"] == "sonnet" and dev["runtime_models"] == ["claude-sonnet-5-5"]
    assert import_session(project, session) == []  # ikinci içe alma kopya üretmez
    assert len(import_session(project, session, include_all=True)) == 1  # yalnız general-purpose kaldı
    events, bad = load_events(project)
    assert bad == 0 and len(events) == 3
    assert "SECRET-CONTENT" not in state_file(project, "metrics.jsonl").read_text(encoding="utf-8")


def test_import_dry_run_writes_nothing(project, tmp_path):
    init_project(project)
    session = make_session(tmp_path, project)
    assert len(import_session(project, session, dry_run=True)) == 2
    assert load_events(project) == ([], 0)


def test_find_session_dir(tmp_path):
    session = make_session(tmp_path, tmp_path)
    assert find_session_dir(session.name, tmp_path / "projects") == session
    with pytest.raises(MetricsError):
        find_session_dir("../../etc", tmp_path / "projects")
    with pytest.raises(MetricsError):
        find_session_dir("99999999-0000-0000-0000-000000000000", tmp_path / "projects")


def test_record_requires_initialized_memory(project):
    assert record(project, "x") is False
    assert not (project / ".agentnexus").exists()


def test_summary_separates_verified_from_reported(project, tmp_path):
    init_project(project)
    import_session(project, make_session(tmp_path, project))
    record(project, "agent_invocation_reported", source="reported", agent="nexus-developer")
    events, _ = load_events(project)
    s = summarize(events, {"developer": "sonnet", "reviewer": "opus"})
    dev = s["agents"]["nexus-developer"]
    assert dev["invocations"] == 2 and dev["from_transcript"] == 1 and dev["reported_only"] == 1
    assert dev["tokens"]["output_tokens"] == 12 and dev["configured_model"] == "sonnet"
    rev = s["agents"]["nexus-reviewer"]
    assert rev["tokens"] is None and rev["runtime_models"] == [] and rev["configured_model"] == "opus"


def test_metrics_cli(project, tmp_path, capsys, monkeypatch):
    claude_home = tmp_path / "claudehome"
    session = make_session(claude_home, project)
    main(["init", "--project-dir", str(project)])
    main(["install", "--scope", "project", "--project-dir", str(project)])
    capsys.readouterr()
    assert main(["metrics", "import-session", "--session-id", session.name, "--claude-dir", str(claude_home),
                 "--project-dir", str(project), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    dev = next(e for e in data["imported"] if e["agent"] == "nexus-developer")
    assert dev["configured_model"] == "sonnet"  # balanced profili, proje kapsamı manifestosu
    assert main(["metrics", "invocation", "--agent", "nexus-architect", "--project-dir", str(project)]) == 0
    capsys.readouterr()
    assert main(["metrics", "summary", "--project-dir", str(project), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    arch = summary["agents"]["nexus-architect"]
    assert arch["tokens"] is None and arch["runtime_models"] == []
    capsys.readouterr()
    assert main(["metrics", "summary", "--project-dir", str(project)]) == 0
    out = capsys.readouterr().out
    assert "tokens unavailable" in out and "runtime=unverified" in out


def test_metrics_invocation_without_memory_fails(project, capsys):
    assert main(["metrics", "invocation", "--agent", "nexus-x", "--project-dir", str(project)]) == 1


def test_other_projects_sessions_are_never_imported(tmp_path):
    """Yalıtım: B projesinde çalışmış bir oturum A projesinin metriklerine girmez."""
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    init_project(a)
    session = make_session(tmp_path / "home", b)
    assert import_session(a, session) == []
    assert load_events(a) == ([], 0)


def test_subdirectory_of_project_is_accepted(tmp_path, project):
    init_project(project)
    (project / "src").mkdir()
    session = make_session(tmp_path / "home", project / "src")
    assert len(import_session(project, session)) == 2
