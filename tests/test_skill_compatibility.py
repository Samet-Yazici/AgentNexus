"""Özel hafıza/checkpoint becerileri ana oturumda Nexus görevine dönüşmez."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from agentnexus import hooks
from agentnexus.memory import init_project
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter
from agentnexus.tasks import TaskStore, now_utc


@pytest.fixture
def active(project, isolated_home):
    init_project(project)
    with TaskStore(project).transaction() as board:
        task, _ = board.add("source change", agent="developer", files=["src"], now=now_utc())
        board.start(task.id, session="s", now=now_utc())
    return project


def invoke(project, target, monkeypatch, capsys, *, mode="session", actor=None,
           transcript=None, tool="Write", session="s"):
    payload = {"cwd": str(project), "session_id": session, "tool_name": tool,
               "tool_input": {"notebook_path" if tool == "NotebookEdit" else "file_path": str(target)}}
    if actor:
        payload.update(actor)
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    monkeypatch.setattr(hooks, "_read_hook_input", lambda: payload)
    code = hooks.run(["guard-write", mode])
    return code, capsys.readouterr().err


@pytest.mark.parametrize("path", ["memory/checkpoint.md", "checkpoints/session.json", "CHECKPOINT.md",
                                 "CLAUDE.md", "docs/3d-design.json", ".claude/memory/notes.md",
                                 ".claude/checkpoints/session.json"])
def test_main_session_custom_notes_do_not_inherit_task_scope(active, monkeypatch, capsys, path):
    assert invoke(active, active / path, monkeypatch, capsys)[0] == 0
    task = TaskStore(active).load().get("T-0001")
    assert task.state == "running" and task.claim is None and task.evidence == []


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "NotebookEdit"])
def test_main_session_auto_memory_is_bound_to_its_transcript(active, isolated_home, monkeypatch, capsys, tool):
    bucket = isolated_home / ".claude/projects/lidar"
    transcript = bucket / "s.jsonl"
    assert invoke(active, bucket / "memory/MEMORY.md", monkeypatch, capsys,
                  transcript=transcript, tool=tool)[0] == 0
    assert invoke(active, isolated_home / ".claude/projects/other/memory/MEMORY.md", monkeypatch, capsys,
                  transcript=transcript, tool=tool)[0] == 2


@pytest.mark.parametrize("path", [".agentnexus/tasks.json", ".agentnexus/config.json",
                                 ".agentnexus/memory/task-board.md", ".agentnexus/learning/learning.jsonl",
                                 ".agentnexus/worktrees/_integration/x.md", ".git/config",
                                 ".claude/settings.json", ".claude/skills/custom/SKILL.md",
                                 ".claude/agents/mine.md", ".claude/plugins/config.json"])
def test_main_session_compatibility_keeps_managed_paths_protected(active, monkeypatch, capsys, path):
    assert invoke(active, active / path, monkeypatch, capsys)[0] == 2


@pytest.mark.parametrize("actor", [{"agent_id": "a", "agent_type": "nexus-developer"},
                                  {"agent_id": "a", "agent_type": "custom-writer"},
                                  {"agent_type": "nexus-developer"}, {"agent_id": ""},
                                  {"agent_id": 0}])
def test_inherited_session_hook_cannot_relax_an_agent_scope(active, monkeypatch, capsys, actor):
    assert invoke(active, active / "checkpoints/session.md", monkeypatch, capsys, actor=actor)[0] == 2
    assert invoke(active, active / ".claude/memory/notes.md", monkeypatch, capsys, actor=actor)[0] == 2


def test_legacy_writer_hook_remains_strict_without_actor_metadata(active, monkeypatch, capsys):
    assert invoke(active, active / "checkpoints/session.md", monkeypatch, capsys, mode="writer")[0] == 2


def test_custom_notes_cannot_cross_an_initialized_project_boundary(active, monkeypatch, capsys):
    nested = active / "nested"
    nested.mkdir()
    init_project(nested)
    assert invoke(active, nested / "memory/checkpoint.md", monkeypatch, capsys)[0] == 2


def test_session_memory_does_not_count_as_an_agent_guard(active, monkeypatch, capsys):
    assert invoke(active, active / "checkpoints/session.md", monkeypatch, capsys)[0] == 0
    assert not hooks.guards_observed(active, "s", None)


@pytest.mark.parametrize("transcript", ["wrong-session", "outside-config", "subagent"])
def test_auto_memory_requires_a_main_transcript_anchor(active, isolated_home, monkeypatch, capsys, transcript):
    bucket = isolated_home / ".claude/projects/lidar"
    anchors = {"wrong-session": bucket / "other.jsonl", "outside-config": active / "s.jsonl",
               "subagent": bucket / "s/subagents/agent-a.jsonl"}
    assert invoke(active, bucket / "memory/MEMORY.md", monkeypatch, capsys,
                  transcript=anchors[transcript])[0] == 2


def test_symlink_cannot_redirect_an_allowed_checkpoint_to_configuration(active, monkeypatch, capsys):
    checkpoint = active / ".claude/checkpoints"
    checkpoint.mkdir(parents=True)
    target = active / ".claude/settings.json"
    target.write_text("{}")
    try:
        (checkpoint / "session.json").symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert invoke(active, checkpoint / "session.json", monkeypatch, capsys)[0] == 2
    assert target.read_text() == "{}"


def test_generated_skills_use_session_write_guard_and_agents_keep_writer_guard():
    assets = ClaudeCodeAdapter().render_assets(resolve_models("balanced"))
    for asset in assets:
        if asset.relpath.startswith("skills/") and "guard-write" in asset.content:
            assert 'command: "agentnexus hook guard-write session"' in asset.content
        if asset.relpath.startswith("agents/") and "guard-write" in asset.content:
            assert 'command: "agentnexus hook guard-write"' in asset.content
            assert 'command: "agentnexus hook guard-write session"' not in asset.content


def test_fast_and_full_cli_accept_the_same_session_write_mode(active, isolated_home):
    payload = json.dumps({"cwd": str(active), "session_id": "s",
                          "tool_input": {"file_path": str(active / "checkpoints/session.md")}})
    code = "from agentnexus.cli import main; raise SystemExit(main(['hook','guard-write','session']))"
    for args in ([sys.executable, "-m", "agentnexus", "hook", "guard-write", "session"],
                 [sys.executable, "-c", code]):
        result = subprocess.run(args, input=payload, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr


def test_session_does_not_write_another_project_in_a_sibling_temp_directory(active, monkeypatch, capsys):
    other = active.parent / "other"
    other.mkdir()
    init_project(other)
    assert invoke(active, other / "memory/checkpoint.md", monkeypatch, capsys)[0] == 2


def test_configured_claude_directory_keeps_settings_protected(active, isolated_home, monkeypatch, capsys):
    config = active / "custom-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    assert invoke(active, config / "settings.json", monkeypatch, capsys)[0] == 2
    transcript = config / "projects/lidar/s.jsonl"
    assert invoke(active, config / "projects/lidar/memory/MEMORY.md", monkeypatch, capsys,
                  transcript=transcript)[0] == 0


def test_auto_memory_cannot_hide_another_initialized_project(active, isolated_home, monkeypatch, capsys):
    bucket = isolated_home / ".claude/projects/lidar"
    other = bucket / "memory/other"
    other.mkdir(parents=True)
    init_project(other)
    assert invoke(active, other / "checkpoint.md", monkeypatch, capsys,
                  transcript=bucket / "s.jsonl")[0] == 2
