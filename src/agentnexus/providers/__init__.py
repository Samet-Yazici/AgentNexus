"""Sağlayıcı kaydı. Yalnızca gerçekten uygulanmış bağdaştırıcılar kayıtlıdır."""

from __future__ import annotations

from agentnexus.providers.base import (
    Asset,
    DetectResult,
    ProviderAdapter,
    UnsupportedProviderError,
)
from agentnexus.providers.claude_code import ClaudeCodeAdapter

_IMPLEMENTED: dict[str, type[ProviderAdapter]] = {
    ClaudeCodeAdapter.name: ClaudeCodeAdapter,
}

DEFAULT_PROVIDER = ClaudeCodeAdapter.name


def available_providers() -> list[str]:
    return sorted(_IMPLEMENTED)


def get_provider(name: str) -> ProviderAdapter:
    if name in _IMPLEMENTED:
        return _IMPLEMENTED[name]()
    raise UnsupportedProviderError(
        f"unknown provider {name!r}; available: {', '.join(available_providers())}"
    )


__all__ = [
    "Asset",
    "DetectResult",
    "ProviderAdapter",
    "UnsupportedProviderError",
    "DEFAULT_PROVIDER",
    "available_providers",
    "get_provider",
]
