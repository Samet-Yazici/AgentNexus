"""Ortam ve kurulum sağlık denetimleri. Hiçbir şey yazmaz."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from agentnexus.fsutil import UnsafePathError, safe_join, sha256_file
from agentnexus.manifest import ManifestError, load_manifest
from agentnexus.memory import ConfigError, load_config, memory_root
from agentnexus.providers.base import ProviderAdapter

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    status: str
    name: str
    detail: str


def run_checks(
    adapter: ProviderAdapter,
    target_dir: Path,
    project_dir: Path,
    detect: bool = True,
) -> list[Check]:
    checks: list[Check] = []
    v = sys.version_info
    checks.append(
        Check(
            OK if v >= (3, 10) else FAIL,
            "python",
            f"{v.major}.{v.minor}.{v.micro} (requires >= 3.10)",
        )
    )

    if detect:
        found = adapter.detect()
        checks.append(Check(OK if found.found else WARN, adapter.name, found.detail))

    if target_dir.exists():
        writable = os.access(target_dir, os.W_OK)
        checks.append(
            Check(OK if writable else FAIL, "target-dir", f"{target_dir} ({'writable' if writable else 'not writable'})")
        )
    else:
        checks.append(Check(OK, "target-dir", f"{target_dir} (does not exist yet; will be created)"))

    try:
        manifest = load_manifest(target_dir)
    except (ManifestError, UnsafePathError) as exc:
        checks.append(Check(FAIL, "manifest", str(exc)))
        manifest = None
    else:
        if manifest is None:
            checks.append(Check(WARN, "manifest", "AgentNexus is not installed in this target"))
        else:
            modified, missing, foreign = [], [], []
            for relpath, digest in manifest.files.items():
                if not adapter.owns_path(relpath):
                    foreign.append(relpath)
                    continue
                try:
                    path = safe_join(target_dir, relpath)
                except UnsafePathError:
                    foreign.append(relpath)
                    continue
                if not path.is_file():
                    missing.append(relpath)
                elif sha256_file(path) != digest:
                    modified.append(relpath)
            checks.append(
                Check(
                    OK,
                    "manifest",
                    f"v{manifest.version}, profile={manifest.profile}, {len(manifest.files)} files",
                )
            )
            if missing:
                checks.append(Check(WARN, "missing-files", ", ".join(sorted(missing))))
            if modified:
                checks.append(
                    Check(WARN, "user-modified", ", ".join(sorted(modified)) + " (will be preserved)")
                )
            if foreign:
                checks.append(
                    Check(FAIL, "manifest-paths", "entries outside AgentNexus namespace: " + ", ".join(foreign))
                )

    try:
        cfg = load_config(project_dir)
    except ConfigError as exc:
        checks.append(Check(FAIL, "project-config", str(exc)))
    else:
        if cfg is None:
            checks.append(Check(WARN, "project-memory", f"{memory_root(project_dir)} not found (run 'agentnexus init')"))
        else:
            checks.append(Check(OK, "project-memory", f"{memory_root(project_dir)} (profile={cfg['profile']})"))
    return checks
