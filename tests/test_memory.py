import json

import pytest

from agentnexus.memory import ConfigError, MEMORY_FILES, init_project, load_config, memory_summary


def test_init_creates_all_files(project):
    result = init_project(project, "economy")
    assert len(result.created) == 1 + len(MEMORY_FILES)
    for name in MEMORY_FILES:
        assert (project / ".agentnexus" / "memory" / name).is_file()
    assert set(MEMORY_FILES) == {"architecture.md", "decisions.md", "progress.md", "tasks.md", "test-results.md"}
    assert load_config(project) == {"profile": "economy", "model_overrides": {}}


def test_init_is_idempotent_and_never_overwrites(project):
    init_project(project)
    tasks = project / ".agentnexus" / "memory" / "tasks.md"
    tasks.write_text("# Tasks\n- [ ] mine\n", encoding="utf-8")
    result = init_project(project, "maximum")
    assert result.created == []
    assert tasks.read_text(encoding="utf-8") == "# Tasks\n- [ ] mine\n"
    assert load_config(project)["profile"] == "balanced"


def test_init_dry_run_writes_nothing(project):
    result = init_project(project, dry_run=True)
    assert result.created
    assert not (project / ".agentnexus").exists()


def test_init_rejects_bad_profile(project):
    with pytest.raises(ValueError):
        init_project(project, "turbo")


def test_load_config_validates(project):
    init_project(project)
    cfg = project / ".agentnexus" / "config.json"
    cfg.write_text(json.dumps({"profile": "balanced", "model_overrides": {"developer": "opus"}}), encoding="utf-8")
    assert load_config(project)["model_overrides"] == {"developer": "opus"}
    cfg.write_text(json.dumps({"profile": "balanced", "model_overrides": {"developer": "x\ny"}}), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(project)
    cfg.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(project)


def test_summary_counts_tasks(project):
    assert memory_summary(project)["initialized"] is False
    init_project(project)
    (project / ".agentnexus" / "memory" / "tasks.md").write_text(
        "# Tasks\n- [ ] a\n- [x] b\n- [X] c\n  - [ ] d\n", encoding="utf-8"
    )
    s = memory_summary(project)
    assert s["initialized"] and s["open_tasks"] == 2 and s["done_tasks"] == 2


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="symlinks need privileges on Windows")
def test_init_refuses_symlinked_memory_dir(project, tmp_path):
    import os
    (project / ".agentnexus").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, project / ".agentnexus" / "memory", target_is_directory=True)
    with pytest.raises(Exception):
        init_project(project)
    assert list(elsewhere.iterdir()) == []
