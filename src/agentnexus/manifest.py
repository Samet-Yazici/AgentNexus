"""Kurulum manifestosu: AgentNexus'un yazdığı her dosya ve SHA-256 özeti."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agentnexus.fsutil import atomic_write_text, safe_join

MANIFEST_RELPATH = "agentnexus/manifest.json"
MANIFEST_SCHEMA = 1


class ManifestError(ValueError):
    """Bozuk ya da tanınmayan manifesto."""


@dataclass
class Manifest:
    provider: str
    version: str
    profile: str
    models: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # göreli yol → sha256
    installed_at: str = ""
    # Yazılmak üzere olan dosyalar (yazmadan ÖNCE kaydedilir). Süreç tam o anda
    # ölürse, bir sonraki kurulum bu dosyanın bize ait olduğunu buradan bilir.
    pending: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        data = {
            "schema": MANIFEST_SCHEMA,
            "provider": self.provider,
            "version": self.version,
            "profile": self.profile,
            "models": dict(sorted(self.models.items())),
            "installed_at": self.installed_at
            or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "files": dict(sorted(self.files.items())),
        }
        if self.pending:
            data["pending"] = sorted(self.pending)
        return json.dumps(data, indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "Manifest":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"manifest is not valid JSON: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
            raise ManifestError("unsupported manifest schema")
        files = data.get("files")
        if not isinstance(files, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in files.items()
        ):
            raise ManifestError("manifest 'files' must map paths to hashes")
        return cls(
            provider=str(data.get("provider", "")),
            version=str(data.get("version", "")),
            profile=str(data.get("profile", "")),
            models={str(k): str(v) for k, v in (data.get("models") or {}).items()},
            files=dict(files),
            installed_at=str(data.get("installed_at", "")),
            pending=[p for p in (data.get("pending") or []) if isinstance(p, str)]
            if isinstance(data.get("pending"), list) else [],
        )


def manifest_path(target_dir: Path) -> Path:
    return target_dir / MANIFEST_RELPATH


def load_manifest(target_dir: Path) -> Manifest | None:
    path = safe_join(target_dir, MANIFEST_RELPATH)
    if not path.is_file():
        return None
    return Manifest.from_json(path.read_text(encoding="utf-8"))


def save_manifest(target_dir: Path, manifest: Manifest) -> None:
    atomic_write_text(safe_join(target_dir, MANIFEST_RELPATH), manifest.to_json())
