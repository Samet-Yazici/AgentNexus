"""Evrensel giriş noktası, Fable orkestratörü ve yedek prosedürü (deterministik testler).

Canlı Claude Code testleri `tests/live/` altındadır ve yalnız AGENTNEXUS_LIVE=1 ile çalışır.
"""

import io
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from agentnexus import gates
from agentnexus.cli import main
from agentnexus.detect import detect
from agentnexus.memory import init_project
from agentnexus.metrics import load_events
from agentnexus.models import parse_probe_output
from agentnexus.profiles import (
    PROFILES, ProfileError, is_restricted_orchestrator, is_valid_model, model_family, resolve_models,
)
from agentnexus.providers.claude_code import ClaudeCodeAdapter
from agentnexus.settings import DEFAULTS
from agentnexus.tasks import Board

from conftest import parse_frontmatter


def run(*args):
    return main([str(a) for a in args])


def out_json(capsys, *args):
    capsys.readouterr()
    code = run(*args)
    return code, json.loads(capsys.readouterr().out)


# --- 1. boş dizin / 2. mevcut proje keşfi ------------------------------------

def test_detect_empty_directory(project):
    (project / ".git").mkdir()
    (project / ".DS_Store").write_text("", encoding="utf-8")
    info = detect(project)
    assert info["kind"] == "empty" and not info["initialized"] and info["refuse_reason"] is None
    assert info["project_root"] == str(project.resolve())


def test_detect_new_project_with_only_metadata(project):
    (project / "README.md").write_text("# idea", encoding="utf-8")
    (project / "LICENSE").write_text("MIT", encoding="utf-8")
    (project / ".gitignore").write_text("x", encoding="utf-8")
    assert detect(project)["kind"] == "new"


@pytest.mark.parametrize("files", [
    {"main.go": "package main", "go.mod": "module x"},
    {"src/lib.rs": "", "Cargo.toml": ""},
    {"index.php": "<?php"},
    {"notes/plan.txt": "x"},          # bilinmeyen yığın: yine "existing"
    {"app.kt": ""},
])
def test_detect_existing_project_any_stack(project, files):
    for rel, content in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    info = detect(project)
    assert info["kind"] == "existing"


def test_detect_reports_but_never_touches_user_claude_config(project):
    (project / "CLAUDE.md").write_text("my rules", encoding="utf-8")
    (project / ".claude" / "agents").mkdir(parents=True)
    (project / ".claude" / "agents" / "my-agent.md").write_text("x", encoding="utf-8")
    (project / ".claude" / "skills" / "my-skill").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (project / "app.py").write_text("print(1)", encoding="utf-8")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    info = detect(project)
    cfg = info["user_claude_config"]
    assert cfg["CLAUDE.md"] and cfg["settings"] and cfg["agents"] == ["my-agent.md"] and cfg["skills"] == ["my-skill"]
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_detect_initialized_from_subdirectory(project):
    init_project(project)
    sub = project / "src" / "deep"
    sub.mkdir(parents=True)
    info = detect(sub)
    assert info["kind"] == "initialized" and info["project_root"] == str(project.resolve())


def test_detect_refuses_home_directory(isolated_home):
    info = detect(isolated_home)
    assert info["refuse_reason"] and "home" in info["refuse_reason"]


def test_detect_does_not_climb_into_home_memory(isolated_home):
    """Ev dizinindeki bir .agentnexus başka projelere "kök" olarak sızmamalı."""
    init_project(isolated_home)
    proj = isolated_home / "work" / "app"
    proj.mkdir(parents=True)
    info = detect(proj)
    assert info["kind"] == "empty" and info["project_root"] == str(proj.resolve())


def test_detect_cli_json(project, capsys):
    code, data = out_json(capsys, "detect", "--project-dir", project, "--json")
    assert code == 0 and data["kind"] == "empty"


def test_empty_directory_initialization_flow(project, capsys):
    """`/nexus` adımları deterministik kısmı: detect → (izinle) init → detect."""
    assert detect(project)["kind"] == "empty"
    assert run("init", "--project-dir", project) == 0
    info = detect(project)
    assert info["kind"] == "initialized"
    assert sorted(p.name for p in (project / ".agentnexus" / "memory").iterdir()) == [
        "architecture.md", "decisions.md", "progress.md", "tasks.md", "test-results.md"]
    # Kullanıcı dosyası oluşturulmadı.
    assert sorted(p.name for p in project.iterdir()) == [".agentnexus"]


# --- 3. global kurulum keşfi -------------------------------------------------

def test_single_global_install_is_discovered_from_any_project(isolated_home, tmp_path, capsys):
    assert run("install", "--project-dir", tmp_path) == 0  # kullanıcı kapsamı, bir kez
    for name in ("alpha", "beta"):
        proj = tmp_path / name
        proj.mkdir()
        code, data = out_json(capsys, "status", "--project-dir", proj, "--json")
        assert data["installed"] and data["effective_scope"] == "user"
        user = next(i for i in data["installations"] if i["scope"] == "user")
        assert "nexus" in user["skills"] and "nexus-orchestrator" in user["agents"]
        assert not (proj / ".claude").exists()  # projeye kurulum yapılmadı


def test_global_assets_contain_no_project_data(tmp_path):
    a = ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
    b = ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
    assert [x.content for x in a] == [x.content for x in b]
    assert not any(str(tmp_path) in x.content for x in a)


def test_install_preserves_existing_user_agents_and_skills(isolated_home, tmp_path):
    claude = isolated_home / ".claude"
    (claude / "agents").mkdir(parents=True)
    (claude / "agents" / "mine.md").write_text("mine", encoding="utf-8")
    (claude / "skills" / "nexus").mkdir(parents=True)
    (claude / "skills" / "nexus" / "SKILL.md").write_text("a user skill that happens to be called nexus", encoding="utf-8")
    (claude / "settings.json").write_text('{"model": "opus"}', encoding="utf-8")
    assert run("install", "--project-dir", tmp_path) == 2  # çakışma raporlanır
    assert (claude / "skills" / "nexus" / "SKILL.md").read_text(encoding="utf-8") == "a user skill that happens to be called nexus"
    assert (claude / "agents" / "mine.md").read_text(encoding="utf-8") == "mine"
    assert (claude / "settings.json").read_text(encoding="utf-8") == '{"model": "opus"}'


# --- 4. projeler arası bağımsız bellek ---------------------------------------

def test_project_memory_is_isolated(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s")
    a, b = tmp_path / "a", tmp_path / "b"
    for p in (a, b):
        p.mkdir()
        run("init", "--project-dir", p)
    run("task", "add", "only in A", "--project-dir", a)
    run("task", "add", "only in B", "--project-dir", b)
    run("task", "add", "also B", "--project-dir", b)
    _, da = out_json(capsys, "task", "list", "--project-dir", a, "--json")
    _, db = out_json(capsys, "task", "list", "--project-dir", b, "--json")
    assert [t["title"] for t in da["tasks"]] == ["only in A"]
    assert [t["title"] for t in db["tasks"]] == ["only in B", "also B"]
    assert "only in B" not in (a / ".agentnexus" / "memory" / "task-board.md").read_text(encoding="utf-8")


# --- profiller ve model hiyerarşisi -----------------------------------------

def test_fable_alias_and_ids_are_valid_and_unknown_ones_are_not():
    for value in ("fable", "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
        assert is_valid_model(value)
    assert not is_valid_model("Fable") and not is_valid_model("fable-5")


def test_model_hierarchy_in_profiles():
    bal = resolve_models("balanced")
    assert bal["orchestrator"] == "fable"
    assert {bal[r] for r in ("architect", "security", "debugger")} == {"opus"}
    assert {bal[r] for r in ("developer", "reviewer", "database")} == {"sonnet"}
    assert {bal[r] for r in ("documentation", "researcher")} == {"haiku"}
    eco = resolve_models("economy")
    assert "fable" not in eco.values() and "opus" not in eco.values()
    assert resolve_models("maximum")["orchestrator"] == "fable"
    assert set(PROFILES) == {"economy", "balanced", "maximum"}


def test_custom_profile_requires_overrides():
    with pytest.raises(ProfileError):
        resolve_models("custom")
    m = resolve_models("custom", {"orchestrator": "opus", "developer": "claude-opus-5-5"})
    assert m["orchestrator"] == "opus" and m["developer"] == "claude-opus-5-5" and m["reviewer"] == "sonnet"


def test_install_custom_profile_via_cli(claude_dir, project):
    assert run("install", "--claude-dir", claude_dir, "--project-dir", project, "--profile", "custom") == 1
    assert run("install", "--claude-dir", claude_dir, "--project-dir", project, "--profile", "custom",
               "--model", "orchestrator=opus") == 0
    fm = parse_frontmatter((claude_dir / "agents" / "nexus-orchestrator.md").read_text(encoding="utf-8"))
    assert fm["model"] == "opus"


@pytest.mark.parametrize("model,family,restricted", [
    ("fable", "fable", False), ("claude-fable-5-2", "fable", False), ("opus", "opus", False),
    ("sonnet", "sonnet", True), ("claude-haiku-5-5", "haiku", True), ("inherit", None, True),
])
def test_model_family(model, family, restricted):
    assert model_family(model) == family and is_restricted_orchestrator(model) is restricted


def test_orchestrator_agent_rendering():
    assets = {a.relpath: a.content for a in ClaudeCodeAdapter().render_assets(resolve_models("balanced"))}
    orch = assets["agents/nexus-orchestrator.md"]
    fm = parse_frontmatter(orch)
    assert fm["model"] == "fable"
    assert "Agent" in fm["tools"] and "Write" not in fm["tools"] and "Edit" not in fm["tools"]
    assert "## Mode: supreme" in orch
    restricted = ClaudeCodeAdapter().render_assets(resolve_models("balanced", {"orchestrator": "sonnet"}))
    assert "## Mode: RESTRICTED fallback" in next(a.content for a in restricted if "orchestrator" in a.relpath)


def test_entry_skill_frontmatter_has_scoped_hook_and_no_tool_preapproval():
    nexus = next(a.content for a in ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
                 if a.relpath == "skills/nexus/SKILL.md")
    front = nexus.split("\n---\n", 1)[0]
    assert "hooks:" in front and "PostToolUse:" in front and 'matcher: "Agent"' in front
    assert "agentnexus hook post-agent" in front
    assert "allowed-tools" not in front
    assert "disable-model-invocation" not in front  # doğal dille tetiklenebilir


# --- 7. orkestratör yedek prosedürü ------------------------------------------

@pytest.fixture
def installed(project, monkeypatch, isolated_home):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s")
    run("init", "--project-dir", project)
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    return project


def _orch_model(project):
    return parse_frontmatter((project / ".claude" / "agents" / "nexus-orchestrator.md").read_text(encoding="utf-8"))["model"]


def test_orchestrator_status_reports_quota_unknown(installed, capsys):
    code, data = out_json(capsys, "orchestrator", "status", "--project-dir", installed, "--json")
    assert data["effective"]["orchestrator_model"] == "fable" and data["effective"]["mode"] == "supreme"
    assert data["quota"]["available"] is False and data["quota"]["value"] is None
    assert not data["effective"]["fallback_active"]


def test_fallback_to_opus_and_restore_at_safe_boundary(installed, capsys):
    run("task", "add", "work", "--project-dir", installed)
    run("task", "start", "T-0001", "--project-dir", installed)
    assert run("orchestrator", "use", "opus", "--project-dir", installed) == 8  # aktif görev var
    assert _orch_model(installed) == "fable"
    run("task", "move", "T-0001", "pending", "--project-dir", installed)  # güvenli sınır
    assert run("orchestrator", "use", "opus", "--project-dir", installed, "--reason", "fable quota") == 0
    assert _orch_model(installed) == "opus"
    assert "## Mode: fallback (Opus)" in (installed / ".claude" / "agents" / "nexus-orchestrator.md").read_text(encoding="utf-8")
    code, data = out_json(capsys, "orchestrator", "status", "--project-dir", installed, "--json")
    assert data["effective"]["fallback_active"] and data["effective"]["mode"] == "fallback"
    assert run("orchestrator", "use", "fable", "--project-dir", installed) == 0
    assert _orch_model(installed) == "fable"
    events, _ = load_events(installed)
    switches = [(e["previous"], e["model"]) for e in events if e["event"] == "orchestrator_switch"]
    assert switches == [("fable", "opus"), ("opus", "fable")]


def test_fallback_only_rewrites_the_orchestrator(installed):
    before = {p.name: p.read_text(encoding="utf-8") for p in (installed / ".claude" / "agents").iterdir()}
    run("orchestrator", "use", "sonnet", "--project-dir", installed)
    after = {p.name: p.read_text(encoding="utf-8") for p in (installed / ".claude" / "agents").iterdir()}
    changed = [n for n in before if before[n] != after[n]]
    assert changed == ["nexus-orchestrator.md"]


def test_fallback_refuses_user_edited_orchestrator(installed, capsys):
    path = installed / ".claude" / "agents" / "nexus-orchestrator.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nmy rule\n", encoding="utf-8")
    capsys.readouterr()
    assert run("orchestrator", "use", "opus", "--project-dir", installed) == 1
    assert "modified by you" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8").endswith("my rule\n")


def test_restricted_orchestrator_cannot_give_final_approval(installed, capsys, isolated_home):
    """v0.2.1: kısıtlılık artık YAPILANDIRILMIŞ modele değil, transcript'ten doğrulanan
    çalışma modeline göre değerlendirilir (ayrıntılı testler: test_approvals.py)."""
    from test_approvals import SESSION, mark_guards, write_transcript, write_review_report

    run("orchestrator", "use", "sonnet", "--project-dir", installed)
    run("task", "add", "core schema", "--priority", "critical", "--no-tests", "--project-dir", installed)
    run("task", "start", "T-0001", "--project-dir", installed, "--session", SESSION)
    mark_guards(installed)   # koruyucu hook'lar görev sırasında çalıştı
    run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve",
        "--project-dir", installed, "--session", SESSION)
    write_review_report(isolated_home, installed)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve",
        "--project-dir", installed, "--session", SESSION)
    write_transcript(isolated_home, installed, model="claude-sonnet-5-5")
    code, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", installed, "--json")
    approval = next(g for g in data["gates"] if g["gate"] == "approval")
    assert approval["status"] == "fail" and "restricted" in approval["detail"]
    assert run("task", "complete", "T-0001", "--project-dir", installed) == 1   # başka oturum tamamlayamaz
    assert run("task", "complete", "T-0001", "--project-dir", installed, "--session", SESSION) == 3
    # Fable geri geldiğinde, güvenli sınırda yeniden onay verilir ve doğrulanır.
    run("orchestrator", "use", "fable", "--project-dir", installed, "--force")
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve",
        "--project-dir", installed, "--session", SESSION)
    write_transcript(isolated_home, installed, model="claude-fable-5-2", agent_id="orch2")
    assert run("task", "complete", "T-0001", "--project-dir", installed, "--session", SESSION) == 0


def test_user_can_approve_critical_task_directly():
    b = Board()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    b.add("x", now=now, priority="critical", requires_tests=False)
    b.start("T-0001", session="s", now=now)
    b.record_review("T-0001", reviewer="reviewer", verdict="approve", summary="", now=now + timedelta(seconds=1))
    b.record_review("T-0001", reviewer="user", verdict="approve", summary="", now=now + timedelta(seconds=2),
                    user_confirmed=True, fingerprint="fixture-content")
    results = {r.gate: r.status for r in gates.evaluate(b.get("T-0001"), DEFAULTS, "fixture-content")}
    assert results["approval"] == gates.PASS and results["review"] == gates.PASS


# --- canlı yoklama çıktısının yorumlanması (gerçek çıktı biçimi) --------------

REAL_OK = {"type": "result", "subtype": "success", "is_error": False, "result": "OK",
           "modelUsage": {"claude-fable-5-2": {"inputTokens": 2, "outputTokens": 5,
                                               "canonicalModel": "claude-fable-5-2"}}}
REAL_404 = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 404,
            "result": "There's an issue with the selected model (claude-nonexistent-9-9). It may not exist "
                      "or you may not have access to it.", "modelUsage": {}}


def test_probe_parse_available():
    r = parse_probe_output(json.dumps(REAL_OK), "fable")
    assert r["available"] and r["runtime_models"] == ["claude-fable-5-2"] and r["runtime_matches_request"]


def test_probe_parse_unavailable_model():
    r = parse_probe_output(json.dumps(REAL_404), "claude-nonexistent-9-9")
    assert not r["available"] and r["api_error_status"] == 404 and "selected model" in r["error"]
    assert r["rate_limited"] is False


def test_probe_parse_rate_limited_and_garbage():
    r = parse_probe_output(json.dumps({"is_error": True, "api_error_status": 429, "result": "limit"}), "fable")
    assert not r["available"] and r["rate_limited"]
    r = parse_probe_output("not json", "fable")
    assert not r["available"] and r["runtime_models"] == []


def test_probe_runtime_mismatch_is_reported():
    data = dict(REAL_OK, modelUsage={"claude-opus-5-5": {}})
    r = parse_probe_output(json.dumps(data), "fable")
    assert r["available"] and not r["runtime_matches_request"]


def test_models_check_static_never_calls_claude(installed, capsys, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: pytest.fail("must not look for claude"))
    code, data = out_json(capsys, "models", "check", "--project-dir", installed, "--json")
    assert code == 0 and data["live"] == [] and data["quota"]["available"] is False
    assert {r["role"] for r in data["configured"]} >= {"orchestrator", "developer"}


# --- hook ---------------------------------------------------------------------

def _hook(monkeypatch, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload) if not isinstance(payload, str) else payload))
    return main(["hook", "subagent-stop"])


def _transcript(path, cwd):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "assistant", "cwd": str(cwd), "timestamp": "2026-11-27T10:00:00Z",
                                "message": {"id": "m", "model": "claude-sonnet-5-5",
                                            "usage": {"input_tokens": 3, "output_tokens": 4}}}) + "\n", encoding="utf-8")
    return path


def test_hook_imports_nexus_subagent(installed, tmp_path, monkeypatch):
    t = _transcript(tmp_path / "s" / "subagents" / "agent-x1.jsonl", installed / "src")
    assert _hook(monkeypatch, {"agent_type": "nexus-developer", "agent_transcript_path": str(t),
                               "cwd": str(installed), "agent_id": "x1", "session_id": "sess"}) == 0
    assert _hook(monkeypatch, {"agent_type": "nexus-developer", "agent_transcript_path": str(t),
                               "cwd": str(installed), "agent_id": "x1", "session_id": "sess"}) == 0
    events = [e for e in load_events(installed)[0] if e["event"] == "agent_invocation"]
    assert len(events) == 1
    assert events[0]["runtime_models"] == ["claude-sonnet-5-5"] and events[0]["configured_model"] == "sonnet"


@pytest.mark.parametrize("payload", [
    "garbage", {}, {"agent_type": "general-purpose", "agent_transcript_path": "/x", "cwd": "/"},
    {"agent_type": "nexus-developer"},
])
def test_hook_never_fails_or_writes_on_bad_input(installed, monkeypatch, payload):
    assert _hook(monkeypatch, payload) == 0
    assert not any(e["event"] == "agent_invocation" for e in load_events(installed)[0])


def test_hook_ignores_uninitialized_project(tmp_path, monkeypatch):
    t = _transcript(tmp_path / "agent-y.jsonl", tmp_path)
    assert _hook(monkeypatch, {"agent_type": "nexus-developer", "agent_transcript_path": str(t),
                               "cwd": str(tmp_path)}) == 0
    assert not (tmp_path / ".agentnexus").exists()


# --- PostToolUse(Agent) hook: canlı gözlenen girdi biçimiyle -----------------

def _session_with_subagents(base, cwd, finished=True, agent_type="nexus-orchestrator", agent_id="o1"):
    session = base / "projects" / "-p" / "sess-1"
    sub = session / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    _transcript(sub / f"agent-{agent_id}.jsonl", cwd)
    (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps({"agentType": agent_type, "finished": finished}), encoding="utf-8")
    transcript_path = session.with_suffix(".jsonl")
    transcript_path.write_text("", encoding="utf-8")
    return transcript_path


def _post_agent(monkeypatch, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    return main(["hook", "post-agent"])


def test_post_agent_hook_imports_finished_nested_subagents(installed, tmp_path, monkeypatch):
    tp = _session_with_subagents(tmp_path, installed)
    _session_with_subagents(tmp_path, installed, agent_type="nexus-developer", agent_id="d1")
    _session_with_subagents(tmp_path, installed, agent_type="nexus-documentation", agent_id="r1", finished=False)
    payload = {"tool_name": "Agent", "transcript_path": str(tp), "cwd": str(installed), "session_id": "sess-1",
               "tool_response": {"agentType": "nexus-orchestrator", "resolvedModel": "claude-fable-5-2"}}
    assert _post_agent(monkeypatch, payload) == 0
    assert _post_agent(monkeypatch, payload) == 0  # tekrar: kopya yok
    agents = sorted(e["agent"] for e in load_events(installed)[0] if e["event"] == "agent_invocation")
    assert agents == ["nexus-developer", "nexus-orchestrator"]  # bitmemiş olan alınmadı


@pytest.mark.parametrize("payload", [
    {"tool_name": "Bash"}, {"tool_name": "Agent"}, {"tool_name": "Agent", "transcript_path": "/nope.jsonl",
                                                    "cwd": "/"},
])
def test_post_agent_hook_ignores_irrelevant_input(installed, monkeypatch, payload):
    assert _post_agent(monkeypatch, payload) == 0
    assert not any(e["event"] == "agent_invocation" for e in load_events(installed)[0])


def test_post_agent_hook_respects_project_isolation(installed, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    tp = _session_with_subagents(tmp_path, other)  # alt ajanlar başka projede çalıştı
    assert _post_agent(monkeypatch, {"tool_name": "Agent", "transcript_path": str(tp), "cwd": str(installed)}) == 0
    assert not any(e["event"] == "agent_invocation" for e in load_events(installed)[0])


def test_stop_event_also_imports(installed, tmp_path, monkeypatch):
    """Arka planda başlatılmış orkestratör: PostToolUse anında bitmemiştir, tur sonundaki Stop onu alır."""
    tp = _session_with_subagents(tmp_path, installed, finished=False)
    payload = {"tool_name": "Agent", "transcript_path": str(tp), "cwd": str(installed)}
    assert _post_agent(monkeypatch, payload) == 0
    assert not any(e["event"] == "agent_invocation" for e in load_events(installed)[0])
    meta = tp.with_suffix("") / "subagents" / "agent-o1.meta.json"
    meta.write_text(json.dumps({"agentType": "nexus-orchestrator", "finished": True}), encoding="utf-8")
    assert _post_agent(monkeypatch, {"hook_event_name": "Stop", "transcript_path": str(tp),
                                     "cwd": str(installed)}) == 0
    assert [e["agent"] for e in load_events(installed)[0] if e["event"] == "agent_invocation"] == [
        "nexus-orchestrator"]


def test_entry_skill_runs_orchestrator_in_foreground():
    nexus = next(a.content for a in ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
                 if a.relpath == "skills/nexus/SKILL.md")
    assert "run_in_background: false" in nexus
    assert "  Stop:" in nexus.split("\n---\n", 1)[0]
