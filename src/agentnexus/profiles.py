"""Model profilleri (economy / balanced / maximum) ve model değeri doğrulaması."""

from __future__ import annotations

import re
from typing import Mapping

ROLES: tuple[str, ...] = (
    "architect",
    "developer",
    "debugger",
    "reviewer",
    "security",
    "researcher",
    "database",
    "documentation",
)

# Dosya yazmayan (salt-okunur) roller. Görev çakışma denetimi ve test kapısı
# varsayılanları bu ayrıma dayanır; sağlayıcıdan bağımsızdır.
READ_ONLY_ROLES: frozenset[str] = frozenset({"reviewer", "security", "researcher"})

# Bağımsız inceleme kararı verebilecekler. "user" = insan onayı.
REVIEWER_ROLES: frozenset[str] = frozenset({"reviewer", "security", "user"})

# Varsayılan olarak test kanıtı isteyen roller (kod değiştiren roller).
TEST_REQUIRED_ROLES: frozenset[str] = frozenset({"developer", "debugger", "database"})

# Claude Code'un ajan ön bilgisinde kabul ettiği takma adlar.
MODEL_ALIASES: frozenset[str] = frozenset({"haiku", "sonnet", "opus", "inherit"})

# Tam model kimliği: "claude-" ile başlar, yalnız küçük harf/rakam/tire/nokta,
# isteğe bağlı "@tarih" ya da "[1m]" gibi son ek içermez (ön bilgiye enjeksiyonu önlemek için dar tutuldu).
_FULL_ID = re.compile(r"^claude-[a-z0-9][a-z0-9.-]{1,80}$")

PROFILES: dict[str, dict[str, str]] = {
    "economy": {
        "architect": "sonnet",
        "developer": "haiku",
        "debugger": "sonnet",
        "reviewer": "haiku",
        "security": "sonnet",
        "researcher": "haiku",
        "database": "haiku",
        "documentation": "haiku",
    },
    "balanced": {
        "architect": "opus",
        "developer": "sonnet",
        "debugger": "sonnet",
        "reviewer": "sonnet",
        "security": "opus",
        "researcher": "sonnet",
        "database": "sonnet",
        "documentation": "haiku",
    },
    "maximum": {
        "architect": "opus",
        "developer": "opus",
        "debugger": "opus",
        "reviewer": "opus",
        "security": "opus",
        "researcher": "opus",
        "database": "opus",
        "documentation": "sonnet",
    },
}

DEFAULT_PROFILE = "balanced"


class ProfileError(ValueError):
    """Geçersiz profil, rol ya da model değeri."""


def is_valid_model(value: str) -> bool:
    return value in MODEL_ALIASES or bool(_FULL_ID.match(value))


def parse_override(text: str) -> tuple[str, str]:
    """`rol=model` biçimindeki komut satırı değerini ayrıştırır."""
    if "=" not in text:
        raise ProfileError(f"model override must look like ROLE=MODEL, got {text!r}")
    role, _, model = text.partition("=")
    role, model = role.strip(), model.strip()
    validate_override(role, model)
    return role, model


def validate_override(role: str, model: str) -> None:
    if role not in ROLES:
        raise ProfileError(f"unknown role {role!r}; expected one of: {', '.join(ROLES)}")
    if not isinstance(model, str) or not is_valid_model(model):
        raise ProfileError(
            f"invalid model {model!r} for role {role!r}; use one of "
            f"{', '.join(sorted(MODEL_ALIASES))} or a full id like 'claude-sonnet-5-5'"
        )


def resolve_models(profile: str, overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """Profil + geçersiz kılmalardan rol→model eşlemesi üretir."""
    if profile not in PROFILES:
        raise ProfileError(f"unknown profile {profile!r}; expected one of: {', '.join(PROFILES)}")
    models = dict(PROFILES[profile])
    for role, model in (overrides or {}).items():
        validate_override(role, model)
        models[role] = model
    return models
