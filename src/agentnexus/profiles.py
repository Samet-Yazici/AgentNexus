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

# Uzmanların üstündeki karar verici. Uzman listesinden (ROLES) ayrı tutulur:
# kod yazmaz, görev atar, çatışmaları çözer, kritik işlere son onayı verir.
ORCHESTRATOR = "orchestrator"
ALL_ROLES: tuple[str, ...] = (ORCHESTRATOR,) + ROLES

# Dosya yazmayan (salt-okunur) roller. Görev çakışma denetimi ve test kapısı
# varsayılanları bu ayrıma dayanır; sağlayıcıdan bağımsızdır.
READ_ONLY_ROLES: frozenset[str] = frozenset({"reviewer", "security", "researcher"})

# Bağımsız inceleme kararı verebilecekler. "user" = insan onayı.
REVIEWER_ROLES: frozenset[str] = frozenset({"reviewer", "security", "user"})

# Kritik görevlere son onay verebilecekler.
APPROVER_ROLES: frozenset[str] = frozenset({ORCHESTRATOR, "user"})

# Varsayılan olarak test kanıtı isteyen roller (kod değiştiren roller).
TEST_REQUIRED_ROLES: frozenset[str] = frozenset({"developer", "debugger", "database"})

# Claude Code'un ajan ön bilgisinde kabul ettiği takma adlar.
# `fable`: Claude Code 2.1.332 `--model` yardımında ve alt ajan belgelerinde doğrulandı.
MODEL_ALIASES: frozenset[str] = frozenset({"haiku", "sonnet", "opus", "fable", "inherit"})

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
    # Fable: orkestratör · Opus: teknik liderlik (mimari, güvenlik, karmaşık hata
    # ayıklama) · Sonnet: geliştirme, inceleme, veritabanı · Haiku: belge, rutin
    # araştırma, bellek bakımı, durum raporu.
    "balanced": {
        "architect": "opus",
        "developer": "sonnet",
        "debugger": "opus",
        "reviewer": "sonnet",
        "security": "opus",
        "researcher": "haiku",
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

# Orkestratör modeli profil başına. economy premium modeli hiç kullanmaz.
ORCHESTRATOR_MODELS: dict[str, str] = {"economy": "sonnet", "balanced": "fable", "maximum": "fable"}

# Kullanıcı tanımlı atamalar: balanced üzerine model_overrides uygulanır; en az
# bir geçersiz kılma şarttır (yoksa balanced'dan farkı olmazdı).
CUSTOM_PROFILE = "custom"
CUSTOM_BASE = "balanced"
PROFILE_NAMES: tuple[str, ...] = ("economy", "balanced", "maximum", CUSTOM_PROFILE)

# Orkestratör yedek zinciri: Fable yoksa Opus tercih edilir, Sonnet kısıtlı yedektir.
FALLBACK_CHAIN: tuple[str, ...] = ("fable", "opus", "sonnet")

DEFAULT_PROFILE = "balanced"


def model_family(model: str) -> str | None:
    """`fable` / `claude-fable-5-2` → "fable"; `inherit` ya da bilinmeyen → None."""
    if model in ("haiku", "sonnet", "opus", "fable"):
        return model
    for family in ("fable", "opus", "sonnet", "haiku"):
        if model.startswith(f"claude-{family}-"):
            return family
    return None


def is_restricted_orchestrator(model: str) -> bool:
    """Opus ve Fable dışındaki orkestratör modeli kısıtlı yedek moddadır."""
    return model_family(model) not in ("fable", "opus")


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
    if role not in ALL_ROLES:
        raise ProfileError(f"unknown role {role!r}; expected one of: {', '.join(ALL_ROLES)}")
    if not isinstance(model, str) or not is_valid_model(model):
        raise ProfileError(
            f"invalid model {model!r} for role {role!r}; use one of "
            f"{', '.join(sorted(MODEL_ALIASES))} or a full id like 'claude-sonnet-5-5'"
        )


def resolve_models(profile: str, overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """Profil + geçersiz kılmalardan rol→model eşlemesi üretir (orkestratör dahil)."""
    if profile == CUSTOM_PROFILE:
        if not overrides:
            raise ProfileError("the custom profile needs at least one model override "
                               "(--model ROLE=MODEL or model_overrides in .agentnexus/config.json)")
        base = CUSTOM_BASE
    elif profile in PROFILES:
        base = profile
    else:
        raise ProfileError(f"unknown profile {profile!r}; expected one of: {', '.join(PROFILE_NAMES)}")
    models = dict(PROFILES[base])
    models[ORCHESTRATOR] = ORCHESTRATOR_MODELS[base]
    for role, model in (overrides or {}).items():
        validate_override(role, model)
        models[role] = model
    return models
