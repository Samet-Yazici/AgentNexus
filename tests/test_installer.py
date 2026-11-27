import json
import os
import sys

import pytest

from agentnexus.installer import (
    CONFLICT, CREATE, MISSING, PRESERVE, REMOVE, REMOVE_STALE, UNCHANGED, UPDATE,
    InstallError, apply_plan, plan_install, plan_uninstall,
)
from agentnexus.manifest import ManifestError, load_manifest, manifest_path
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter

ADAPTER = ClaudeCodeAdapter()
TOTAL = 20


def install(target, profile="balanced", overrides=None):
    plan = plan_install(ADAPTER, target, profile, resolve_models(profile, overrides))
    apply_plan(plan, ADAPTER)
    return plan


def uninstall(target):
    plan = plan_uninstall(ADAPTER, target)
    apply_plan(plan, ADAPTER)
    return plan


def snapshot(root):
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_fresh_install_creates_all_and_manifest(claude_dir):
    plan = install(claude_dir)
    assert len(plan.by_kind(CREATE)) == TOTAL
    m = load_manifest(claude_dir)
    assert m.provider == "claude-code" and m.profile == "balanced" and len(m.files) == TOTAL
    assert (claude_dir / "agents" / "nexus-security.md").is_file()
    assert (claude_dir / "skills" / "nexus-continue" / "SKILL.md").is_file()


def test_dry_run_writes_nothing(claude_dir):
    plan = plan_install(ADAPTER, claude_dir, "balanced", resolve_models("balanced"))
    assert plan.has_changes
    assert not claude_dir.exists()


def test_install_is_idempotent(claude_dir):
    install(claude_dir)
    before = snapshot(claude_dir)
    before.pop("agentnexus/manifest.json")
    plan = install(claude_dir)
    assert len(plan.by_kind(UNCHANGED)) == TOTAL and not plan.has_changes
    after = snapshot(claude_dir)
    after.pop("agentnexus/manifest.json")
    assert before == after


def test_existing_user_files_are_never_overwritten(claude_dir):
    (claude_dir / "agents").mkdir(parents=True)
    user_agent = claude_dir / "agents" / "nexus-developer.md"
    user_agent.write_text("my own agent", encoding="utf-8")
    other = claude_dir / "agents" / "my-agent.md"
    other.write_text("unrelated", encoding="utf-8")
    settings = claude_dir / "settings.json"
    settings.write_text('{"x": 1}', encoding="utf-8")
    claude_md = claude_dir / "CLAUDE.md"
    claude_md.write_text("rules", encoding="utf-8")

    plan = install(claude_dir)
    conflicts = plan.by_kind(CONFLICT)
    assert [a.relpath for a in conflicts] == ["agents/nexus-developer.md"]
    assert user_agent.read_text(encoding="utf-8") == "my own agent"
    assert "agents/nexus-developer.md" not in load_manifest(claude_dir).files

    uninstall(claude_dir)
    assert user_agent.read_text(encoding="utf-8") == "my own agent"
    assert other.read_text(encoding="utf-8") == "unrelated"
    assert settings.read_text(encoding="utf-8") == '{"x": 1}'
    assert claude_md.read_text(encoding="utf-8") == "rules"


def test_uninstall_restores_previous_state(claude_dir):
    (claude_dir / "agents").mkdir(parents=True)
    (claude_dir / "agents" / "keep.md").write_text("k", encoding="utf-8")
    (claude_dir / "skills" / "mine").mkdir(parents=True)
    (claude_dir / "skills" / "mine" / "SKILL.md").write_text("s", encoding="utf-8")
    before = snapshot(claude_dir)
    install(claude_dir)
    plan = uninstall(claude_dir)
    assert len(plan.by_kind(REMOVE)) == TOTAL
    assert snapshot(claude_dir) == before
    assert not any(p.name.startswith("nexus-") for p in (claude_dir / "skills").iterdir())
    assert not (claude_dir / "agentnexus").exists()
    assert (claude_dir / "agents").is_dir()


def test_user_modifications_preserved_on_reinstall_and_uninstall(claude_dir):
    install(claude_dir)
    edited = claude_dir / "agents" / "nexus-reviewer.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nMy extra rule.\n", encoding="utf-8")
    content = edited.read_text(encoding="utf-8")

    plan = install(claude_dir, "maximum")
    assert [a.relpath for a in plan.by_kind(PRESERVE)] == ["agents/nexus-reviewer.md"]
    assert edited.read_text(encoding="utf-8") == content
    assert "agents/nexus-reviewer.md" in load_manifest(claude_dir).files

    plan = uninstall(claude_dir)
    assert [a.relpath for a in plan.by_kind(PRESERVE)] == ["agents/nexus-reviewer.md"]
    assert edited.read_text(encoding="utf-8") == content
    assert not manifest_path(claude_dir).exists()


def test_profile_change_updates_models(claude_dir):
    install(claude_dir, "economy")
    agent = claude_dir / "agents" / "nexus-developer.md"
    assert "model: haiku" in agent.read_text(encoding="utf-8")
    plan = install(claude_dir, "maximum", {"documentation": "claude-sonnet-5-5"})
    assert plan.by_kind(UPDATE)
    assert "model: opus" in agent.read_text(encoding="utf-8")
    doc = claude_dir / "agents" / "nexus-documentation.md"
    assert "model: claude-sonnet-5-5" in doc.read_text(encoding="utf-8")
    assert load_manifest(claude_dir).profile == "maximum"


def test_deleted_file_is_recreated(claude_dir):
    install(claude_dir)
    (claude_dir / "skills" / "nexus-fix" / "SKILL.md").unlink()
    plan = install(claude_dir)
    assert [a.relpath for a in plan.by_kind(CREATE)] == ["skills/nexus-fix/SKILL.md"]


def test_uninstall_reports_missing(claude_dir):
    install(claude_dir)
    (claude_dir / "agents" / "nexus-database.md").unlink()
    plan = uninstall(claude_dir)
    assert [a.relpath for a in plan.by_kind(MISSING)] == ["agents/nexus-database.md"]


def test_stale_manifest_entries_removed_only_if_unmodified(claude_dir):
    install(claude_dir)
    mpath = manifest_path(claude_dir)
    data = json.loads(mpath.read_text(encoding="utf-8"))
    old = claude_dir / "agents" / "nexus-old.md"
    old.write_text("old", encoding="utf-8")
    from agentnexus.fsutil import sha256_text
    data["files"]["agents/nexus-old.md"] = sha256_text("old")
    edited = claude_dir / "agents" / "nexus-older.md"
    edited.write_text("edited", encoding="utf-8")
    data["files"]["agents/nexus-older.md"] = sha256_text("original")
    mpath.write_text(json.dumps(data), encoding="utf-8")

    plan = install(claude_dir)
    assert [a.relpath for a in plan.by_kind(REMOVE_STALE)] == ["agents/nexus-old.md"]
    assert not old.exists()
    assert edited.read_text(encoding="utf-8") == "edited"


def test_tampered_manifest_cannot_delete_foreign_files(claude_dir, tmp_path):
    install(claude_dir)
    victim = claude_dir / "settings.json"
    victim.write_text("{}", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    from agentnexus.fsutil import sha256_text
    mpath = manifest_path(claude_dir)
    data = json.loads(mpath.read_text(encoding="utf-8"))
    data["files"]["settings.json"] = sha256_text("{}")
    data["files"]["../outside.txt"] = sha256_text("x")
    data["files"]["skills/nexus-x/../../settings.json"] = sha256_text("{}")
    mpath.write_text(json.dumps(data), encoding="utf-8")

    uninstall(claude_dir)
    assert victim.read_text(encoding="utf-8") == "{}"
    assert outside.read_text(encoding="utf-8") == "x"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlink_targets_are_refused(claude_dir, tmp_path):
    (claude_dir / "agents").mkdir(parents=True)
    real = tmp_path / "real.md"
    real.write_text("real", encoding="utf-8")
    os.symlink(real, claude_dir / "agents" / "nexus-architect.md")
    plan = install(claude_dir)
    assert "agents/nexus-architect.md" in [a.relpath for a in plan.by_kind(CONFLICT)]
    assert real.read_text(encoding="utf-8") == "real"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinked_skills_dir_is_refused(claude_dir, tmp_path):
    claude_dir.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, claude_dir / "skills", target_is_directory=True)
    plan = install(claude_dir)
    assert len(plan.by_kind(CONFLICT)) == 11
    assert list(elsewhere.iterdir()) == []


def test_corrupt_manifest_is_an_error(claude_dir):
    install(claude_dir)
    manifest_path(claude_dir).write_text("garbage", encoding="utf-8")
    with pytest.raises(ManifestError):
        plan_uninstall(ADAPTER, claude_dir)


def test_foreign_provider_manifest_rejected(claude_dir):
    install(claude_dir)
    mpath = manifest_path(claude_dir)
    data = json.loads(mpath.read_text(encoding="utf-8"))
    data["provider"] = "codex"
    mpath.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(InstallError):
        plan_install(ADAPTER, claude_dir, "balanced", resolve_models("balanced"))


def test_uninstall_without_manifest_is_noop(claude_dir):
    claude_dir.mkdir()
    (claude_dir / "agents").mkdir()
    (claude_dir / "agents" / "nexus-architect.md").write_text("user's", encoding="utf-8")
    plan = uninstall(claude_dir)
    assert plan.actions == []
    assert (claude_dir / "agents" / "nexus-architect.md").read_text(encoding="utf-8") == "user's"


def test_file_created_after_planning_is_not_overwritten(claude_dir):
    plan = plan_install(ADAPTER, claude_dir, "balanced", resolve_models("balanced"))
    racer = claude_dir / "agents" / "nexus-architect.md"
    racer.parent.mkdir(parents=True)
    racer.write_text("appeared meanwhile", encoding="utf-8")
    apply_plan(plan, ADAPTER)
    assert racer.read_text(encoding="utf-8") == "appeared meanwhile"
    assert "agents/nexus-architect.md" not in load_manifest(claude_dir).files


def test_file_edited_after_planning_is_not_removed(claude_dir):
    install(claude_dir)
    plan = plan_uninstall(ADAPTER, claude_dir)
    edited = claude_dir / "agents" / "nexus-architect.md"
    edited.write_text("edited meanwhile", encoding="utf-8")
    apply_plan(plan, ADAPTER)
    assert edited.read_text(encoding="utf-8") == "edited meanwhile"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinked_manifest_dir_is_refused(claude_dir, tmp_path):
    claude_dir.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, claude_dir / "agentnexus", target_is_directory=True)
    with pytest.raises(Exception):
        install(claude_dir)
    assert list(elsewhere.iterdir()) == []
