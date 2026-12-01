"""Kurulu kullanıcı becerileri ve etkin plugin'ler yalnız metadata olarak keşfedilir."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentnexus.cli import main
from agentnexus import hooks
from agentnexus.memory import init_project
from agentnexus.tasks import TaskStore, now_utc
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter


def skill(root, name, description="Use for project design", extra="", body="PRIVATE BODY NEVER CATALOGUED"):
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}\n", encoding="utf-8")
    return path


def catalogue(project, capsys, *args):
    capsys.readouterr()
    code = main(["extensions", "list", "--project-dir", str(project), "--json", *args])
    assert code == 0
    return json.loads(capsys.readouterr().out)


def plugin(home, project, *, enabled=True, scope="user", project_path=None, manifest=None):
    directory = home / ".claude/plugins/cache/community/superpowers/1.0"
    directory.mkdir(parents=True)
    metadata = directory / ".claude-plugin/plugin.json"
    metadata.parent.mkdir()
    metadata.write_text(json.dumps(manifest or {"name": "superpowers"}))
    settings = home / ".claude/settings.json"
    settings.write_text(json.dumps({"enabledPlugins": {"superpowers@community": enabled}}))
    record = {"scope": scope, "installPath": str(directory), "version": "1.0"}
    if project_path is not None:
        record["projectPath"] = str(project_path)
    registry = home / ".claude/plugins/installed_plugins.json"
    registry.write_text(json.dumps({"version": 2, "plugins": {"superpowers@community": [record]}}))
    skill(directory / "skills", "brainstorming", "Brainstorm a design")
    return directory


def test_user_and_project_skills_are_discovered_without_reading_bodies(project, isolated_home, capsys):
    skill(isolated_home / ".claude/skills", "checkpoint", "User checkpoint")
    skill(project / ".claude/skills", "checkpoint", "Project checkpoint")
    skill(project / ".claude/skills", "design-3d", "Create a 3D design")
    data = catalogue(project, capsys)
    by_name = {item["id"]: item for item in data["items"]}
    assert set(by_name) == {"checkpoint", "design-3d"}
    assert by_name["checkpoint"]["source"] == "user"
    assert by_name["checkpoint"]["description"] == "User checkpoint"
    assert "PRIVATE BODY" not in json.dumps(data)


@pytest.mark.parametrize("disabled", [True, False])
def test_installed_plugin_must_also_be_enabled(project, isolated_home, capsys, disabled):
    plugin(isolated_home, project, enabled=not disabled)
    ids = {item["id"] for item in catalogue(project, capsys)["items"]}
    assert ("superpowers:brainstorming" in ids) is not disabled


def test_project_disable_overrides_user_plugin_enable(project, isolated_home, capsys):
    plugin(isolated_home, project)
    path = project / ".claude/settings.local.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"enabledPlugins": {"superpowers@community": False}}))
    assert not catalogue(project, capsys)["items"]


def test_another_project_installation_is_not_used(project, isolated_home, capsys):
    plugin(isolated_home, project, scope="project", project_path=project.parent / "other")
    assert not catalogue(project, capsys)["items"]


def test_manifest_skill_paths_stay_in_plugin(project, isolated_home, capsys):
    directory = plugin(isolated_home, project, manifest={"name": "superpowers", "skills": ["./extra", "../../escape"]})
    skill(directory / "extra", "design-3d")
    skill(directory.parent.parent / "escape", "escape")
    data = catalogue(project, capsys)
    assert {item["id"] for item in data["items"]} == {"superpowers:brainstorming", "superpowers:design-3d"}


def test_user_only_hooked_and_forked_skills_report_invocation_constraints(project, capsys):
    root = project / ".claude/skills"
    skill(root, "manual", extra="disable-model-invocation: true\n")
    skill(root, "hooked", extra="hooks:\n  PreToolUse: []\n")
    skill(root, "forked", extra="context: fork\n")
    items = {item["id"]: item for item in catalogue(project, capsys)["items"]}
    assert items["manual"]["model_invocable"] is False
    assert items["hooked"]["has_hooks"] is True
    assert items["forked"]["context"] == "fork"


def test_mcp_configuration_is_reported_without_executing_or_exposing_it(project, isolated_home, capsys):
    directory = plugin(isolated_home, project)
    (directory / ".mcp.json").write_text(json.dumps({"mcpServers": {"design-3d": {
        "command": "NEVER_EXECUTE_ME", "env": {"TOKEN": "PRIVATE_CONFIG_VALUE"}}}}))
    data = catalogue(project, capsys)
    mcp = [item for item in data["items"] if item["kind"] == "mcp"]
    assert len(mcp) == 1 and mcp[0]["id"] == "superpowers:design-3d"
    assert mcp[0]["availability"] == "configured-unverified"
    assert "PRIVATE_CONFIG_VALUE" not in json.dumps(data) and "NEVER_EXECUTE_ME" not in json.dumps(data)


def test_catalogue_filters_names_and_metadata_without_persisting_them(project, capsys):
    root = project / ".claude/skills"
    skill(root, "nexus-test")
    skill(root, "secret-description", "api_key=sk-" + "x" * 30)
    skill(root, "design-3d", "Design models")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    data = catalogue(project, capsys, "--query", "design", "--limit", "1")
    assert len(data["items"]) == 1 and data["items"][0]["id"] == "design-3d"
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before
    data = catalogue(project, capsys)
    assert "nexus-test" not in {item["id"] for item in data["items"]}
    assert "sk-" + "x" * 30 not in json.dumps(data)


def test_writing_agents_can_invoke_skills_but_read_only_agents_and_fable_cannot():
    data = ClaudeCodeAdapter().agents_json(resolve_models("balanced"))
    for name in ("developer", "debugger", "architect", "database", "documentation"):
        assert "Skill" in data["nexus-" + name]["tools"]
        assert data["nexus-" + name]["hooks"]["PreToolUse"]
        assert any(entry["matcher"] == "Skill" for entry in data["nexus-" + name]["hooks"]["PreToolUse"])
    for name in ("orchestrator", "reviewer", "security", "researcher"):
        assert "Skill" not in data["nexus-" + name]["tools"]


@pytest.fixture
def active_skill(project):
    init_project(project)
    with TaskStore(project).transaction() as board:
        task, _ = board.add("use design skill", agent="developer", files=["src"], now=now_utc())
        board.start(task.id, session="s", now=now_utc())
    return project


def skill_call(project, monkeypatch, *, actor=True):
    payload = {"cwd": str(project), "session_id": "s", "tool_name": "Skill",
               "tool_input": {"skill": "design-3d"}}
    if actor:
        payload.update(agent_id="a", agent_type="nexus-developer")
    monkeypatch.setattr(hooks, "_read_hook_input", lambda: payload)
    return hooks.run(["guard-skill"])


def test_skill_invocation_rechecks_current_metadata_and_claims_only_its_task(active_skill, monkeypatch):
    skill(active_skill / ".claude/skills", "design-3d")
    assert skill_call(active_skill, monkeypatch) == 0
    task = TaskStore(active_skill).load().get("T-0001")
    assert task.claim["agent_id"] == "a" and task.evidence == []
    assert not hooks.guards_observed(active_skill, "s", None)
    skill(active_skill / ".claude/skills", "design-3d", extra="disable-model-invocation: true\n")
    assert skill_call(active_skill, monkeypatch) == 2


@pytest.mark.parametrize("extra", ["disable-model-invocation: true\n", "hooks:\n  PreToolUse: []\n", "context: fork\n"])
def test_task_agents_cannot_auto_invoke_user_only_hooked_or_forked_skills(active_skill, monkeypatch, extra):
    skill(active_skill / ".claude/skills", "design-3d", extra=extra)
    assert skill_call(active_skill, monkeypatch) == 2


def test_skill_guard_requires_active_task_and_actor(project, monkeypatch):
    init_project(project)
    skill(project / ".claude/skills", "design-3d")
    assert skill_call(project, monkeypatch) == 2
    assert skill_call(project, monkeypatch, actor=False) == 2


def test_unrecognized_registry_and_corrupt_settings_do_not_advertise_plugin(project, isolated_home, capsys):
    plugin(isolated_home, project)
    (isolated_home / ".claude/settings.json").write_text("{broken")
    data = catalogue(project, capsys)
    assert not data["items"] and data["warnings"]


def test_catalogue_does_not_export_a_secret_used_as_a_skill_name(project, capsys):
    skill(project / ".claude/skills", "sk-" + "x" * 30)
    assert not catalogue(project, capsys)["items"]


def test_legacy_checkpoint_command_is_discovered_without_its_body(project, capsys):
    path = project / ".claude/commands/checkpoint.md"
    path.parent.mkdir(parents=True)
    path.write_text("Save PRIVATE CHECKPOINT BODY", encoding="utf-8")
    data = catalogue(project, capsys)
    assert [i["id"] for i in data["items"]] == ["checkpoint"]
    assert "PRIVATE CHECKPOINT BODY" not in json.dumps(data)


def test_no_network_plugin_path_is_read(project, isolated_home, capsys):
    plugin(isolated_home, project, manifest={"name": "superpowers", "skills": ["https://example.invalid/skill"]})
    assert {i["id"] for i in catalogue(project, capsys)["items"]} == {"superpowers:brainstorming"}


def test_catalogue_read_budget_is_reported(project, monkeypatch, capsys):
    from agentnexus import extensions
    monkeypatch.setattr(extensions, "MAX_SCAN", 3)
    for i in range(6):
        skill(project / ".claude/skills", f"skill-{i}")
    data = catalogue(project, capsys, "--limit", "50")
    assert len(data["items"]) == 3 and data["truncated"]


def test_fifo_metadata_cannot_block_catalogue(project, isolated_home):
    import os
    import subprocess
    import sys
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO unavailable on this platform")
    path = isolated_home / ".claude/settings.json"
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    result = subprocess.run([sys.executable, "-m", "agentnexus", "extensions", "list", "--json",
                             "--project-dir", str(project)], capture_output=True, timeout=5)
    assert result.returncode == 0


def test_optional_skills_are_in_both_installed_and_json_prompts():
    data = ClaudeCodeAdapter().agents_json(resolve_models("balanced"))
    assert "Optional user skills" in data["nexus-developer"]["prompt"]
    assert "extensions list" in data["nexus-orchestrator"]["prompt"]
    assert "Optional user skills" not in data["nexus-reviewer"]["prompt"]


@pytest.mark.parametrize("header", [
    "context: fork # comment\n", "context: 'fork' # comment\n", 'context: "fork" # comment\n',
    "context: !!str fork\n", "defaults: &value\n  hooks: {}\n<<: *value\n",
    "'hooks': {}\n", "context: unknown\n",
])
def test_yaml_variants_cannot_hide_forked_or_hooked_skill_from_guard(active_skill, monkeypatch, header):
    skill(active_skill / ".claude/skills", "design-3d", extra=header)
    assert skill_call(active_skill, monkeypatch) == 2


def test_bom_frontmatter_does_not_hide_hooks(active_skill, monkeypatch):
    path = skill(active_skill / ".claude/skills", "design-3d", extra="hooks: {}\n")
    path.write_text("\ufeff" + path.read_text(), encoding="utf-8")
    assert skill_call(active_skill, monkeypatch) == 2


@pytest.mark.parametrize("body", [
    "Plain body without metadata", "\n---\nhooks: {}\n---\nbody",
    "# heading\n---\ncontext: fork\n---\nbody", "\n\ufeff---\nhooks: {}\n---\nbody",
], ids=["body-only", "padded-header", "prefaced-header", "padded-bom"])
def test_unrecognized_headers_never_authorize_a_task_skill(active_skill, monkeypatch, body):
    path = active_skill / ".claude/skills/design-3d/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    assert skill_call(active_skill, monkeypatch) == 2


def test_unparsed_personal_skill_cannot_authorize_a_shadowed_project_skill(active_skill, isolated_home, monkeypatch):
    skill(active_skill / ".claude/skills", "design-3d")
    skill(isolated_home / ".claude/skills", "design-3d", extra="'context': fork\n")
    assert skill_call(active_skill, monkeypatch) == 2
