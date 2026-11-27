"""`agentnexus` komut satırı arayüzü."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from agentnexus import __version__
from agentnexus.doctor import FAIL, run_checks
from agentnexus.installer import (
    CONFLICT,
    CREATE,
    MISSING,
    PRESERVE,
    REMOVE,
    REMOVE_STALE,
    UNCHANGED,
    UPDATE,
    InstallError,
    Plan,
    apply_plan,
    plan_install,
    plan_uninstall,
)
from agentnexus.manifest import ManifestError, load_manifest
from agentnexus.memory import ConfigError, init_project, load_config, memory_summary
from agentnexus.profiles import DEFAULT_PROFILE, PROFILES, ProfileError, parse_override, resolve_models
from agentnexus.providers import (
    DEFAULT_PROVIDER,
    PLANNED,
    UnsupportedProviderError,
    available_providers,
    get_provider,
)

EXIT_OK, EXIT_ERROR, EXIT_CONFLICT = 0, 1, 2

_SYMBOLS = {
    CREATE: "+",
    UPDATE: "~",
    UNCHANGED: "=",
    CONFLICT: "!",
    PRESERVE: "*",
    REMOVE: "-",
    REMOVE_STALE: "-",
    MISSING: "?",
}


def _add_target_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--provider",
        default=DEFAULT_PROVIDER,
        help=f"provider adapter (available: {', '.join(available_providers())}; "
        f"planned: {', '.join(PLANNED)})",
    )
    p.add_argument(
        "--scope",
        choices=("user", "project"),
        default="user",
        help="install into the user config dir (~/.claude) or <project>/.claude",
    )
    p.add_argument("--project-dir", type=Path, default=Path.cwd(), help="project directory (default: cwd)")
    p.add_argument(
        "--claude-dir",
        type=Path,
        default=None,
        help="explicit target directory; overrides --scope and CLAUDE_CONFIG_DIR",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentnexus",
        description="Install specialist agents, workflow skills and per-project memory for AI coding tools.",
    )
    parser.add_argument("--version", action="version", version=f"agentnexus {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create .agentnexus/ project memory (never overwrites)")
    p_init.add_argument("--project-dir", type=Path, default=Path.cwd())
    p_init.add_argument("--profile", choices=sorted(PROFILES), default=DEFAULT_PROFILE)
    p_init.add_argument("--dry-run", action="store_true", help="show what would be created")

    p_install = sub.add_parser("install", help="install namespaced agents and skills")
    _add_target_args(p_install)
    p_install.add_argument(
        "--profile",
        choices=sorted(PROFILES),
        default=None,
        help="model profile (default: project config, else balanced)",
    )
    p_install.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="ROLE=MODEL",
        help="override the model for one role, e.g. --model developer=opus (repeatable)",
    )
    p_install.add_argument("--dry-run", action="store_true", help="show the plan; write nothing")

    p_uninstall = sub.add_parser("uninstall", help="remove files installed by AgentNexus")
    _add_target_args(p_uninstall)
    p_uninstall.add_argument("--dry-run", action="store_true", help="show the plan; delete nothing")

    p_doctor = sub.add_parser("doctor", help="check environment and installation health")
    _add_target_args(p_doctor)
    p_doctor.add_argument("--no-detect", action="store_true", help="skip running 'claude --version'")

    p_status = sub.add_parser("status", help="show installation and project memory status")
    _add_target_args(p_status)
    p_status.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


def _print_plan(plan: Plan, dry_run: bool) -> None:
    verb = "Would" if dry_run else "Did"
    print(f"{plan.operation.capitalize()} plan for {plan.target_dir}" + (" (dry run)" if dry_run else ""))
    if plan.profile:
        print(f"  profile: {plan.profile}")
    for action in plan.actions:
        line = f"  {_SYMBOLS.get(action.kind, ' ')} {action.kind:<12} {action.relpath}"
        if action.reason:
            line += f"  ({action.reason})"
        print(line)
    counts = plan.counts()
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"
    print(f"{verb}: {summary}")


def _target(args: argparse.Namespace):
    adapter = get_provider(args.provider)
    target = adapter.resolve_target_dir(args.scope, args.project_dir, args.claude_dir)
    return adapter, target


def cmd_init(args: argparse.Namespace) -> int:
    result = init_project(args.project_dir, args.profile, dry_run=args.dry_run)
    prefix = "would create" if args.dry_run else "created"
    for path in result.created:
        print(f"  + {prefix}: {path}")
    for path in result.existing:
        print(f"  = exists (kept): {path}")
    print(f"{len(result.created)} {prefix}, {len(result.existing)} already present.")
    return EXIT_OK


def cmd_install(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    cfg = load_config(args.project_dir) or {}
    profile = args.profile or cfg.get("profile") or DEFAULT_PROFILE
    overrides = dict(cfg.get("model_overrides", {}))
    for item in args.model:
        role, model = parse_override(item)
        overrides[role] = model
    models = resolve_models(profile, overrides)
    plan = plan_install(adapter, target, profile, models)
    if not args.dry_run:
        apply_plan(plan, adapter)
    _print_plan(plan, args.dry_run)
    sys.stdout.flush()
    if plan.by_kind(CONFLICT):
        print(
            "Some files were skipped because they already exist and are not managed by "
            "AgentNexus. Rename or remove them yourself, then re-run install.",
            file=sys.stderr,
        )
        return EXIT_CONFLICT
    return EXIT_OK


def cmd_uninstall(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    plan = plan_uninstall(adapter, target)
    if not plan.actions and load_manifest(target) is None:
        print(f"AgentNexus is not installed in {target} (no manifest). Nothing to do.")
        return EXIT_OK
    if not args.dry_run:
        apply_plan(plan, adapter)
    _print_plan(plan, args.dry_run)
    preserved = plan.by_kind(PRESERVE)
    if preserved:
        print(f"{len(preserved)} user-modified file(s) were kept and are no longer tracked.")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    checks = run_checks(adapter, target, args.project_dir, detect=not args.no_detect)
    for c in checks:
        print(f"[{c.status.upper():4}] {c.name}: {c.detail}")
    return EXIT_ERROR if any(c.status == FAIL for c in checks) else EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    adapter, target = _target(args)
    manifest = load_manifest(target)
    mem = memory_summary(args.project_dir)
    data = {
        "version": __version__,
        "provider": adapter.name,
        "target_dir": str(target),
        "installed": manifest is not None,
        "installed_version": manifest.version if manifest else None,
        "profile": manifest.profile if manifest else None,
        "models": manifest.models if manifest else {},
        "file_count": len(manifest.files) if manifest else 0,
        "project_memory": mem,
    }
    if args.json:
        print(json.dumps(data, indent=2))
        return EXIT_OK
    print(f"AgentNexus {__version__} - provider: {adapter.display_name}")
    print(f"Target: {target}")
    if manifest:
        print(f"Installed: v{manifest.version}, profile={manifest.profile}, {len(manifest.files)} files")
        for role, model in sorted(manifest.models.items()):
            print(f"  nexus-{role:<14} {model}")
    else:
        print("Installed: no")
    if mem["initialized"]:
        print(f"Project memory: {mem['path']}")
        print(f"  tasks: {mem['open_tasks']} open, {mem['done_tasks']} done")
        missing = [n for n, ok in mem["files"].items() if not ok]
        if missing:
            print(f"  missing files: {', '.join(missing)}")
    else:
        print("Project memory: not initialized (run 'agentnexus init')")
    return EXIT_OK


_COMMANDS = {
    "init": cmd_init,
    "install": cmd_install,
    "uninstall": cmd_uninstall,
    "doctor": cmd_doctor,
    "status": cmd_status,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _COMMANDS[args.command](args)
    except (
        UnsupportedProviderError,
        ProfileError,
        ConfigError,
        ManifestError,
        InstallError,
        ValueError,
        OSError,
    ) as exc:
        print(f"agentnexus: error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
