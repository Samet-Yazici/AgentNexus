"""Sağlayıcı bağdaştırıcı arayüzü."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class Asset:
    """Hedef dizine yazılacak tek bir dosya."""

    relpath: str  # her zaman "/" ayraçlı göreli yol
    content: str
    kind: str  # "agent" | "skill"


@dataclass(frozen=True)
class DetectResult:
    found: bool
    detail: str


class UnsupportedProviderError(LookupError):
    """İstenen sağlayıcı bu sürümde uygulanmamış."""


class ProviderAdapter(ABC):
    """Bir yapay zekâ kodlama aracına varlık kuran bağdaştırıcı."""

    name: str
    display_name: str

    @abstractmethod
    def resolve_target_dir(
        self, scope: str, project_dir: Path | None, override: Path | None
    ) -> Path:
        """Varlıkların kurulacağı dizini döndürür."""

    @abstractmethod
    def render_assets(self, models: Mapping[str, str]) -> list[Asset]:
        """Rol→model eşlemesine göre kurulacak dosyaları üretir."""

    @abstractmethod
    def detect(self) -> DetectResult:
        """Aracın kurulu olup olmadığını salt-okunur biçimde denetler."""

    @abstractmethod
    def owns_path(self, relpath: str) -> bool:
        """Göreli yolun bu bağdaştırıcının ad alanında olup olmadığı."""
