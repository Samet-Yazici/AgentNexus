import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentnexus import __version__
from agentnexus.cli import main


def run(*args):
    return main([str(a) for a in args])


def test_full_lifecycle_in_temp_home(isolated_home, project, capsys):
    real_home_claude = Path(os.path.expanduser("~")) / ".claude"
    assert str(real_home_claude).startswith(str(isolated_home))

    assert run("init", "--project-dir", project, "--profile", "economy") == 0
    assert run("install", "--project-dir", project, "--dry-run") == 0
    assert not (isolated_home / ".claude").exists()

    assert run("install", "--project-dir", project) == 0
    target = isolated_home / ".claude"
    assert (target / "agents" / "nexus-developer.md").is_file()
    # Proje yapılandırmasındaki profil kullanılmalı.
    assert "model: haiku" in (target / "agents" / "nexus-developer.md").read_text(encoding="utf-8")

    capsys.readouterr()
    assert run("status", "--project-dir", project, "--json") == 0
    status = json.loads(capsys.readouterr().out)
    assert status["installed"] and status["profile"] == "economy" and status["file_count"] == 20
    assert status["project_memory"]["initialized"]

    assert run("doctor", "--project-dir", project, "--no-detect") == 0
    assert run("uninstall", "--project-dir", project, "--dry-run") == 0
    assert (target / "agents" / "nexus-developer.md").is_file()
    assert run("uninstall", "--project-dir", project) == 0
    assert not (target / "agents" / "nexus-developer.md").exists()
    assert not (target / "agentnexus").exists()
    # Proje belleği kaldırmadan etkilenmez.
    assert (project / ".agentnexus" / "memory" / "tasks.md").is_file()


def test_project_scope(project):
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    assert (project / ".claude" / "skills" / "nexus-plan" / "SKILL.md").is_file()


def test_model_override_flag(claude_dir, project):
    assert run("install", "--claude-dir", claude_dir, "--project-dir", project,
               "--model", "reviewer=claude-opus-5-5") == 0
    assert "model: claude-opus-5-5" in (claude_dir / "agents" / "nexus-reviewer.md").read_text(encoding="utf-8")


def test_invalid_override_fails_without_writing(claude_dir, project, capsys):
    assert run("install", "--claude-dir", claude_dir, "--project-dir", project,
               "--model", "reviewer=gpt-5") == 1
    assert "invalid model" in capsys.readouterr().err
    assert not claude_dir.exists()


def test_conflict_exit_code(claude_dir, project):
    (claude_dir / "agents").mkdir(parents=True)
    (claude_dir / "agents" / "nexus-architect.md").write_text("mine", encoding="utf-8")
    assert run("install", "--claude-dir", claude_dir, "--project-dir", project) == 2
    assert (claude_dir / "agents" / "nexus-architect.md").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("provider", ["codex", "gemini-cli"])
def test_unknown_provider_errors(provider, claude_dir, project, capsys):
    assert run("install", "--provider", provider, "--claude-dir", claude_dir, "--project-dir", project) == 1
    assert "unknown provider" in capsys.readouterr().err
    assert not claude_dir.exists()


def test_uninstall_when_not_installed(claude_dir, project, capsys):
    assert run("uninstall", "--claude-dir", claude_dir, "--project-dir", project) == 0
    assert "not installed" in capsys.readouterr().out


def test_doctor_reports_corrupt_manifest(claude_dir, project):
    run("install", "--claude-dir", claude_dir, "--project-dir", project)
    (claude_dir / "agentnexus" / "manifest.json").write_text("nope", encoding="utf-8")
    assert run("doctor", "--claude-dir", claude_dir, "--project-dir", project, "--no-detect") == 1


def test_doctor_flags_user_modified(claude_dir, project, capsys):
    run("install", "--claude-dir", claude_dir, "--project-dir", project)
    (claude_dir / "agents" / "nexus-architect.md").write_text("edited", encoding="utf-8")
    capsys.readouterr()
    assert run("doctor", "--claude-dir", claude_dir, "--project-dir", project, "--no-detect") == 0
    assert "user-modified" in capsys.readouterr().out


def test_module_entry_point_subprocess(tmp_path, isolated_home):
    env = dict(os.environ, HOME=str(isolated_home), USERPROFILE=str(isolated_home))
    env.pop("CLAUDE_CONFIG_DIR", None)
    proc = subprocess.run(
        [sys.executable, "-m", "agentnexus", "--version"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0 and __version__ in proc.stdout
    target = tmp_path / "c"
    proc = subprocess.run(
        [sys.executable, "-m", "agentnexus", "install", "--claude-dir", str(target),
         "--project-dir", str(tmp_path)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (target / "agentnexus" / "manifest.json").is_file()
