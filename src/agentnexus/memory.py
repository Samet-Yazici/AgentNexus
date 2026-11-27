"""Proje başına kalıcı bellek: .agentnexus/ altında düz Markdown dosyaları."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from agentnexus.fsutil import atomic_write_text, safe_join
from agentnexus.profiles import DEFAULT_PROFILE, PROFILE_NAMES, ProfileError, validate_override

MEMORY_DIRNAME = ".agentnexus"
CONFIG_FILENAME = "config.json"

MEMORY_FILES: dict[str, str] = {
    "architecture.md": (
        "# Architecture\n\n"
        "<!-- Maintained by AgentNexus agents (nexus-scan, nexus-architect). "
        "Describe stack, modules, entry points, build/test commands and conventions. -->\n\n"
        "_Not scanned yet. Run the `nexus-scan` skill._\n"
    ),
    "decisions.md": (
        "# Decisions\n\n"
        "<!-- Append one entry per decision:\n"
        "## YYYY-MM-DD — Title\n"
        "- Context:\n- Decision:\n- Consequences:\n-->\n"
    ),
    "progress.md": (
        "# Progress\n\n"
        "<!-- Append a dated entry at the end of each work session: what changed, "
        "what is next, open questions. -->\n"
    ),
    "tasks.md": (
        "# Tasks\n\n"
        "<!-- Ordered task list. Use `- [ ]` for open and `- [x]` for done. "
        "Maintained by nexus-plan and nexus-dev. -->\n"
    ),
    "test-results.md": (
        "# Test Results\n\n"
        "<!-- Appended by nexus-test: date, command, pass/fail counts, failing tests. -->\n"
    ),
}


class ConfigError(ValueError):
    pass


@dataclass
class InitResult:
    created: list[Path]
    existing: list[Path]


def memory_root(project_dir: Path) -> Path:
    return Path(project_dir) / MEMORY_DIRNAME


def default_config(profile: str = DEFAULT_PROFILE) -> dict:
    return {"profile": profile, "model_overrides": {}}


def init_project(project_dir: Path, profile: str = DEFAULT_PROFILE, dry_run: bool = False) -> InitResult:
    """Bellek dizinini oluşturur. Var olan dosyalara asla dokunmaz (idempotent)."""
    if profile not in PROFILE_NAMES:  # profil adını doğrula
        raise ProfileError(f"unknown profile {profile!r}; expected one of: {', '.join(PROFILE_NAMES)}")
    root = memory_root(project_dir)
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise ConfigError(f"{root} exists and is not a regular directory")
    # safe_join: .agentnexus/memory bir sembolik bağsa proje dışına yazmayı reddeder.
    wanted: dict[Path, str] = {
        safe_join(project_dir, f"{MEMORY_DIRNAME}/{CONFIG_FILENAME}"): json.dumps(
            default_config(profile), indent=2
        )
        + "\n"
    }
    for name, content in MEMORY_FILES.items():
        wanted[safe_join(project_dir, f"{MEMORY_DIRNAME}/memory/{name}")] = content
    created, existing = [], []
    for path, content in wanted.items():
        if path.exists() or path.is_symlink():
            existing.append(path)
            continue
        created.append(path)
        if not dry_run:
            atomic_write_text(path, content)
    return InitResult(created, existing)


def load_config(project_dir: Path) -> dict | None:
    path = memory_root(project_dir) / CONFIG_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    profile = data.get("profile", DEFAULT_PROFILE)
    overrides = data.get("model_overrides", {}) or {}
    if not isinstance(profile, str) or not isinstance(overrides, dict):
        raise ConfigError(f"{path}: 'profile' must be a string and 'model_overrides' an object")
    try:
        if profile not in PROFILE_NAMES:
            raise ProfileError(f"unknown profile {profile!r}; expected one of: {', '.join(PROFILE_NAMES)}")
        for role, model in overrides.items():
            validate_override(role, model)
    except ProfileError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return {"profile": profile, "model_overrides": dict(overrides)}


def memory_summary(project_dir: Path) -> dict:
    """Durum komutu için özet: dosya varlığı ve görev sayıları."""
    root = memory_root(project_dir)
    files = {}
    for name in MEMORY_FILES:
        path = root / "memory" / name
        files[name] = path.is_file()
    open_tasks = done_tasks = 0
    tasks = root / "memory" / "tasks.md"
    if tasks.is_file():
        for line in tasks.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("- [ ]"):
                open_tasks += 1
            elif stripped.lower().startswith("- [x]"):
                done_tasks += 1
    return {
        "initialized": root.is_dir(),
        "path": str(root),
        "files": files,
        "open_tasks": open_tasks,
        "done_tasks": done_tasks,
    }
