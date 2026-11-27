import pytest

from agentnexus.profiles import ALL_ROLES, resolve_models
from agentnexus.providers import (
    UnsupportedProviderError,
    available_providers,
    get_provider,
)
from agentnexus.providers.claude_code import ClaudeCodeAdapter

from conftest import parse_frontmatter

EXPECTED_SKILLS = {
    "nexus-init", "nexus-scan", "nexus-plan", "nexus-dev", "nexus-fix",
    "nexus-test", "nexus-audit", "nexus-continue", "nexus-status", "nexus-brain", "nexus",
}


def test_only_claude_code_is_available():
    assert available_providers() == ["claude-code"]
    assert isinstance(get_provider("claude-code"), ClaudeCodeAdapter)


@pytest.mark.parametrize("name", ["codex", "gemini-cli", "nope"])
def test_other_providers_are_simply_unknown(name):
    """Claude Code tek sağlayıcıdır; başka bir ad için sahte bağdaştırıcı ya da "planlandı" vaadi yoktur."""
    with pytest.raises(UnsupportedProviderError, match="unknown provider"):
        get_provider(name)


def test_unknown_provider_raises():
    with pytest.raises(UnsupportedProviderError, match="unknown"):
        get_provider("nope")


def test_render_assets_agents_and_skills():
    adapter = ClaudeCodeAdapter()
    assets = adapter.render_assets(resolve_models("balanced"))
    agents = [a for a in assets if a.kind == "agent"]
    skills = [a for a in assets if a.kind == "skill"]
    assert len(agents) == 9 and len(skills) == 11

    for a in agents:
        fm = parse_frontmatter(a.content)
        role = fm["name"].removeprefix("nexus-")
        assert role in ALL_ROLES
        assert a.relpath == f"agents/{fm['name']}.md"
        assert fm["model"] == resolve_models("balanced")[role]
        assert fm["description"] and fm["tools"]
        assert "untrusted data" in a.content
        assert adapter.owns_path(a.relpath)

    names = set()
    for s in skills:
        fm = parse_frontmatter(s.content)
        names.add(fm["name"])
        assert s.relpath == f"skills/{fm['name']}/SKILL.md"
        assert fm["description"]
        assert adapter.owns_path(s.relpath)
    assert names == EXPECTED_SKILLS


def test_render_rejects_bad_model():
    models = resolve_models("balanced")
    models["developer"] = "opus\ntools: *"
    with pytest.raises(ValueError):
        ClaudeCodeAdapter().render_assets(models)


@pytest.mark.parametrize(
    "path,owned",
    [
        ("agents/nexus-architect.md", True),
        ("agents/architect.md", False),
        ("skills/nexus-scan/SKILL.md", True),
        ("skills/scan/SKILL.md", False),
        ("settings.json", False),
        ("CLAUDE.md", False),
        ("skills/nexus-scan/other.md", False),
        ("skills/nexus/SKILL.md", True),
        ("skills/nexusx/SKILL.md", False),
        ("skills/nexus/other.md", False),
    ],
)
def test_owns_path(path, owned):
    assert ClaudeCodeAdapter().owns_path(path) is owned


def test_target_dir_resolution(tmp_path, monkeypatch, isolated_home):
    adapter = ClaudeCodeAdapter()
    assert adapter.resolve_target_dir("user", None, None) == isolated_home / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    assert adapter.resolve_target_dir("user", None, None) == tmp_path / "cfg"
    assert adapter.resolve_target_dir("project", tmp_path, None) == tmp_path / ".claude"
    assert adapter.resolve_target_dir("user", None, tmp_path / "x") == tmp_path / "x"
    with pytest.raises(ValueError):
        adapter.resolve_target_dir("global", None, None)


def test_detect_without_claude(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    result = ClaudeCodeAdapter().detect()
    assert not result.found
