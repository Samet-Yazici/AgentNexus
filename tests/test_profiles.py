import pytest

from agentnexus.profiles import (
    PROFILES,
    ROLES,
    ProfileError,
    is_valid_model,
    parse_override,
    resolve_models,
)


def test_every_profile_covers_every_role_with_valid_models():
    assert set(PROFILES) == {"economy", "balanced", "maximum"}
    for name, mapping in PROFILES.items():
        assert set(mapping) == set(ROLES), name
        assert all(is_valid_model(m) for m in mapping.values()), name


def test_eight_roles():
    assert len(ROLES) == 8


@pytest.mark.parametrize("value", ["haiku", "sonnet", "opus", "inherit", "claude-sonnet-5-5", "claude-opus-4-1-20250805"])
def test_valid_models(value):
    assert is_valid_model(value)


@pytest.mark.parametrize(
    "value",
    ["", "gpt-4", "Sonnet", "claude-", "opus\ntools: Bash", "claude-x y", "claude-sonnet\"", "../opus"],
)
def test_invalid_models_rejected(value):
    assert not is_valid_model(value)


def test_resolve_with_override():
    models = resolve_models("economy", {"developer": "opus"})
    assert models["developer"] == "opus"
    assert models["documentation"] == "haiku"


def test_unknown_profile_and_role():
    with pytest.raises(ProfileError):
        resolve_models("ultra")
    with pytest.raises(ProfileError):
        resolve_models("balanced", {"hacker": "opus"})


def test_parse_override():
    assert parse_override("security = claude-opus-5-5") == ("security", "claude-opus-5-5")
    with pytest.raises(ProfileError):
        parse_override("security")
    with pytest.raises(ProfileError):
        parse_override("security=gpt")
