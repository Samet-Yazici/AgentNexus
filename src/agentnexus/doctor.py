"""Ortam, kurulum ve proje belleği sağlık denetimleri. Hiçbir şey yazmaz."""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from agentnexus import __version__
from agentnexus.fsutil import UnsafePathError, safe_join, sha256_file
from agentnexus.manifest import ManifestError, load_manifest
from agentnexus.memory import MEMORY_FILES, ConfigError, load_config, memory_root
from agentnexus.providers.base import ProviderAdapter

OK, WARN, FAIL = "ok", "warn", "fail"

# AgentNexus'un canlı testlerle doğrulandığı Claude Code sürümü.
VERIFIED_CLAUDE_CODE = (2, 1, 332)


def _parse_version(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(g) for g in match.groups()) if match else None


@dataclass
class Check:
    status: str
    name: str
    detail: str

    def to_dict(self) -> dict:
        return {"status": self.status, "name": self.name, "detail": self.detail}


def inspect_target(adapter: ProviderAdapter, target_dir: Path, scope: str) -> dict:
    """Bir kurulum hedefinin durumu: kurulu mu, hangi ajan/skill, eksik/değişmiş dosyalar."""
    info: dict = {
        "scope": scope,
        "target_dir": str(target_dir),
        "installed": False,
        "version": None,
        "profile": None,
        "models": {},
        "agents": [],
        "skills": [],
        "file_count": 0,
        "missing": [],
        "modified": [],
        "foreign": [],
        "error": None,
    }
    try:
        manifest = load_manifest(target_dir)
    except (ManifestError, UnsafePathError) as exc:
        info["error"] = str(exc)
        return info
    if manifest is None:
        return info
    info.update(
        installed=True,
        provider=manifest.provider,
        version=manifest.version,
        profile=manifest.profile,
        models=dict(manifest.models),
        file_count=len(manifest.files),
    )
    for relpath, digest in sorted(manifest.files.items()):
        if not adapter.owns_path(relpath):
            info["foreign"].append(relpath)
            continue
        try:
            path = safe_join(target_dir, relpath)
        except UnsafePathError:
            info["foreign"].append(relpath)
            continue
        if not path.is_file():
            info["missing"].append(relpath)
            continue
        if sha256_file(path) != digest:
            info["modified"].append(relpath)
        parts = relpath.split("/")
        if parts[0] == "agents":
            info["agents"].append(parts[1].removesuffix(".md"))
        elif parts[0] == "skills":
            info["skills"].append(parts[1])
    return info


def memory_health(project_dir: Path, stale_after: timedelta | None = None, session: str | None = None) -> dict:
    """Proje belleğinin sağlığı: dosyalar, yapılandırma, görev deposu, metrikler."""
    # Döngüsel içe aktarmayı önlemek için yerel içe aktarma.
    from agentnexus.metrics import load_events
    from agentnexus.settings import load_settings
    from agentnexus.tasks import STATES, TaskError, TaskStore, now_utc

    root = memory_root(project_dir)
    health: dict = {
        "initialized": root.is_dir(),
        "path": str(root),
        "files": {name: (root / "memory" / name).is_file() for name in MEMORY_FILES},
        "config_error": None,
        "settings_error": None,
        "test_command": None,
        "tasks_file": False,
        "tasks_error": None,
        "task_counts": {},
        "interrupted": [],
        "metrics_events": 0,
        "metrics_bad_lines": 0,
        # v0.3.0: durum dizini (varsayılan: proje dışı) ve görev çalışma alanları
        "state": None,
        "workspace": None,
        # Eski (v0.1) serbest biçimli tasks.md sayaçları
        "open_tasks": 0,
        "done_tasks": 0,
    }
    tasks_md = root / "memory" / "tasks.md"
    if tasks_md.is_file():
        for line in tasks_md.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("- [ ]"):
                health["open_tasks"] += 1
            elif stripped.lower().startswith("- [x]"):
                health["done_tasks"] += 1
    if not health["initialized"]:
        return health
    try:
        load_config(project_dir)
    except ConfigError as exc:
        health["config_error"] = str(exc)
    try:
        settings = load_settings(project_dir)
    except ConfigError as exc:
        health["settings_error"] = str(exc)
        settings = None
    if settings:
        health["test_command"] = settings["quality_gates"]["test_command"]
    store = TaskStore(project_dir)
    try:
        health["tasks_file"] = store.exists()
        board = store.load()
    except (TaskError, UnsafePathError, OSError) as exc:
        health["tasks_error"] = str(exc)
    else:
        counts = {s: 0 for s in STATES}
        for t in board.tasks.values():
            counts[t.state] += 1
        health["task_counts"] = counts
        if stale_after is None:
            minutes = settings["recovery"]["stale_after_minutes"] if settings else 30
            stale_after = timedelta(minutes=minutes)
        health["interrupted"] = [t.id for t in board.interrupted(session, now_utc(), stale_after)]
    try:
        from agentnexus import state as state_mod
        from agentnexus.cli_state import _report
        report = _report(store)
        directory = state_mod.state_dir(project_dir)
        probe = directory if directory.exists() else directory.parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        report["writable"] = os.access(probe, os.W_OK)
        health["state"] = report
    except (TaskError, OSError, ValueError) as exc:
        health["state"] = {"error": str(exc)}
    if settings:
        try:
            from agentnexus.cli_flow import workspace_summary
            health["workspace"] = workspace_summary(project_dir, settings)
        except (OSError, ValueError) as exc:
            health["workspace"] = {"error": str(exc)}
    try:
        events, bad = load_events(project_dir)
        health["metrics_events"], health["metrics_bad_lines"] = len(events), bad
    except (UnsafePathError, OSError) as exc:
        health["metrics_bad_lines"] = -1
        health["tasks_error"] = health["tasks_error"] or str(exc)
    return health


def _target_checks(adapter: ProviderAdapter, info: dict) -> list[Check]:
    scope = info["scope"]
    target = Path(info["target_dir"])
    checks: list[Check] = []
    if target.exists():
        writable = os.access(target, os.W_OK)
        checks.append(Check(OK if writable else FAIL, f"target-dir[{scope}]",
                            f"{target} ({'writable' if writable else 'not writable'})"))
    else:
        checks.append(Check(OK, f"target-dir[{scope}]", f"{target} (does not exist yet; will be created)"))
    if info["error"]:
        checks.append(Check(FAIL, f"manifest[{scope}]", info["error"]))
        return checks
    if not info["installed"]:
        checks.append(Check(WARN, f"manifest[{scope}]", "AgentNexus is not installed in this target"))
        return checks
    checks.append(Check(OK, f"manifest[{scope}]",
                        f"v{info['version']}, profile={info['profile']}, {info['file_count']} files, "
                        f"{len(info['agents'])} agents, {len(info['skills'])} skills"))
    if info["missing"]:
        checks.append(Check(WARN, f"missing-files[{scope}]",
                            ", ".join(info["missing"]) + " (run 'agentnexus install' to restore)"))
    if info["modified"]:
        checks.append(Check(WARN, f"user-modified[{scope}]", ", ".join(info["modified"]) + " (will be preserved)"))
    if info["foreign"]:
        checks.append(Check(FAIL, f"manifest-paths[{scope}]",
                            "entries outside AgentNexus namespace: " + ", ".join(info["foreign"])))
    return checks


def _memory_checks(project_dir: Path, health: dict) -> list[Check]:
    checks: list[Check] = []
    if health["config_error"]:
        checks.append(Check(FAIL, "project-config", health["config_error"]))
    if not health["initialized"]:
        checks.append(Check(WARN, "project-memory", f"{health['path']} not found (run 'agentnexus init')"))
        return checks
    if health["settings_error"] and health["settings_error"] != health["config_error"]:
        checks.append(Check(FAIL, "runtime-settings", health["settings_error"]))
    if not health["config_error"]:
        cfg = load_config(project_dir)
        profile = cfg["profile"] if cfg else "default"
        checks.append(Check(OK, "project-memory", f"{health['path']} (profile={profile})"))
    missing = [n for n, ok in health["files"].items() if not ok]
    if missing:
        checks.append(Check(WARN, "memory-files", "missing: " + ", ".join(missing)))
    if not health["settings_error"]:
        if health["test_command"]:
            checks.append(Check(OK, "test-command", "pinned: " + " ".join(health["test_command"])))
        else:
            checks.append(Check(WARN, "test-command",
                                "not pinned: the tests gate accepts any executed command that exits 0. Pin it "
                                "with 'agentnexus config test-command -- <command>'"))
    if health["tasks_error"]:
        checks.append(Check(FAIL, "task-store", health["tasks_error"]))
    elif health["tasks_file"]:
        counts = ", ".join(f"{k}={v}" for k, v in health["task_counts"].items() if v)
        checks.append(Check(OK, "task-store", counts or "no tasks"))
    st = health.get("state") or {}
    if st.get("error"):
        checks.append(Check(FAIL, "task-state", st["error"]))
    elif st:
        where = f"{st['location']} location: {st['state_dir']}"
        if not st.get("writable", True):
            checks.append(Check(FAIL, "task-state",
                                f"{where} is not writable. In a sandboxed session allow that directory (see "
                                "'agentnexus sandbox-settings') or keep the state in the project with 'agentnexus "
                                "state location project' (your own terminal)"))
        else:
            hard = [p for p in st["problems"] if "no journal yet" not in p]
            if hard:
                checks.append(Check(WARN, "task-state", f"{where}; " + "; ".join(hard)
                                    + " ('agentnexus state repair')"))
            else:
                checks.append(Check(OK, "task-state", f"{where}; journal seq {st['journal_seq']}"))
        if st.get("legacy_state_pending_migration"):
            checks.append(Check(OK, "task-state-migration",
                                "v0.2.x state found in the project; it is migrated (backed up, not deleted) by "
                                "the next task command or 'agentnexus state migrate'"))
    ws = health.get("workspace") or {}
    if ws.get("error"):
        checks.append(Check(WARN, "workspace", ws["error"]))
    elif ws:
        if ws["mode"] == "worktree":
            detail = "one git worktree per task (isolation of work, not a security sandbox)"
            if ws["pending"]:
                detail += (f"; {ws['pending']} integrated commit(s) not yet applied to '{ws['base_branch']}' "
                           "('agentnexus integrate --apply')")
            checks.append(Check(OK, "workspace", detail))
        else:
            checks.append(Check(OK, "workspace", f"shared project directory: {ws['reason']} — tasks are not "
                                                 "isolated from each other and the scope check on actual "
                                                 "changes is unavailable"))
    if health["interrupted"]:
        checks.append(Check(WARN, "interrupted-tasks",
                            ", ".join(health["interrupted"]) + " (run 'agentnexus task recover')"))
    if health["metrics_bad_lines"]:
        checks.append(Check(WARN, "metrics", f"{health['metrics_bad_lines']} unreadable line(s) in metrics.jsonl"))
    return checks


def run_checks(
    adapter: ProviderAdapter,
    targets: list[tuple[str, Path]],
    project_dir: Path,
    detect: bool = True,
) -> list[Check]:
    checks: list[Check] = []
    v = sys.version_info
    checks.append(Check(OK if v >= (3, 10) else FAIL, "python", f"{v.major}.{v.minor}.{v.micro} (requires >= 3.10)"))
    if detect:
        found = adapter.detect()
        checks.append(Check(OK if found.found else WARN, adapter.name, found.detail))
        version = _parse_version(found.detail) if found.found else None
        verified = ".".join(map(str, VERIFIED_CLAUDE_CODE))
        if version is not None and version < VERIFIED_CLAUDE_CODE:
            checks.append(Check(WARN, "claude-code-version",
                                f"{'.'.join(map(str, version))} is older than {verified}, the version AgentNexus "
                                "was verified with (nested subagents, skill hooks and --fallback-model may differ)"))
        elif version is not None and version > VERIFIED_CLAUDE_CODE:
            checks.append(Check(OK, "claude-code-version",
                                f"{'.'.join(map(str, version))} is newer than the verified {verified}; hook and "
                                "transcript behaviour is re-checked only by the live test suite"))

    # Skill'ler ve koruyucu hook'lar `agentnexus` komutunu PATH'ten çağırır.
    cli = shutil.which("agentnexus")
    if cli is None:
        checks.append(Check(WARN, "agentnexus-cli",
                            "'agentnexus' is not on PATH: skills fall back to degraded mode and guard / metrics "
                            "hooks cannot run inside Claude Code"))
    else:
        checks.append(Check(OK, "agentnexus-cli", cli))

    infos = [inspect_target(adapter, target, scope) for scope, target in targets]
    for info in infos:
        checks.extend(_target_checks(adapter, info))
    installed = [i for i in infos if i["installed"]]
    for info in installed:
        if info["version"] and info["version"] != __version__:
            checks.append(Check(WARN, f"upgrade[{info['scope']}]",
                                f"installed files are v{info['version']} but this is agentnexus v{__version__}; "
                                "run 'agentnexus install' to upgrade (user-edited files are kept)"))
    if installed and all(i["scope"] == "project" for i in installed):
        checks.append(Check(OK, "guard-hooks",
                            "project-scope agents: Claude Code runs their guard hooks only after you accept the "
                            "workspace trust dialog, and never in 'claude -p' runs (use a user-scope install or "
                            "'claude --agents \"$(agentnexus agents-json)\"' there)"))
    if len(infos) > 1 and not installed:
        checks.append(Check(WARN, "installation", "AgentNexus is not installed in any scope"))
    scopes = {i["scope"] for i in installed}
    if {"user", "project"} <= scopes:
        checks.append(Check(WARN, "installation",
                            "installed in both user and project scope; in this project the project-scope "
                            "copies take precedence"))
    checks.extend(_memory_checks(project_dir, memory_health(project_dir)))
    return checks
