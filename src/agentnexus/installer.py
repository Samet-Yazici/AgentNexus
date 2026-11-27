"""Kurulum ve kaldırma: önce plan, sonra uygulama. Kuru çalışma yalnız plandır."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from agentnexus import __version__
from agentnexus.fsutil import UnsafePathError, atomic_write_text, safe_join, sha256_file, sha256_text
from agentnexus.manifest import MANIFEST_RELPATH, Manifest, load_manifest, manifest_path, save_manifest
from agentnexus.providers.base import ProviderAdapter

# Eylem türleri
CREATE = "create"
UPDATE = "update"
UNCHANGED = "unchanged"
CONFLICT = "conflict"  # bize ait olmayan dosya var: dokunulmaz
PRESERVE = "preserve"  # kullanıcı bizim dosyamızı düzenlemiş: dokunulmaz
REMOVE = "remove"
REMOVE_STALE = "remove-stale"
MISSING = "missing"

_WRITES = {CREATE, UPDATE}
_DELETES = {REMOVE, REMOVE_STALE}


@dataclass
class Action:
    kind: str
    relpath: str
    reason: str = ""
    content: str | None = None
    digest: str | None = None
    # Uygulama anında diskte beklenen özet (None = dosya yok olmalı). Plan ile
    # uygulama arasında dosya değişirse eylem atlanır.
    expected: str | None = None


@dataclass
class Plan:
    operation: str  # "install" | "uninstall"
    target_dir: Path
    actions: list[Action] = field(default_factory=list)
    profile: str = ""
    models: dict[str, str] = field(default_factory=dict)

    def by_kind(self, kind: str) -> list[Action]:
        return [a for a in self.actions if a.kind == kind]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.actions:
            out[a.kind] = out.get(a.kind, 0) + 1
        return out

    @property
    def has_changes(self) -> bool:
        return any(a.kind in _WRITES | _DELETES for a in self.actions)


class InstallError(RuntimeError):
    pass


def _current_digest(path: Path) -> str | None:
    if path.is_symlink() or not path.exists():
        return None
    if not path.is_file():
        return "<not-a-file>"
    return sha256_file(path)


def plan_install(
    adapter: ProviderAdapter,
    target_dir: Path,
    profile: str,
    models: Mapping[str, str],
) -> Plan:
    manifest = load_manifest(target_dir)
    if manifest is not None and manifest.provider != adapter.name:
        raise InstallError(
            f"{manifest_path(target_dir)} belongs to provider {manifest.provider!r}, "
            f"not {adapter.name!r}"
        )
    recorded = manifest.files if manifest else {}
    pending = set(manifest.pending) if manifest else set()
    plan = Plan("install", target_dir, profile=profile, models=dict(models))
    rendered = adapter.render_assets(models)
    rendered_paths = set()

    for asset in rendered:
        rendered_paths.add(asset.relpath)
        new_digest = sha256_text(asset.content)
        try:
            path = safe_join(target_dir, asset.relpath)
        except UnsafePathError as exc:
            plan.actions.append(Action(CONFLICT, asset.relpath, str(exc)))
            continue
        on_disk = _current_digest(path)
        if path.is_symlink():
            plan.actions.append(Action(CONFLICT, asset.relpath, "path is a symlink"))
        elif asset.relpath not in recorded:
            if on_disk is None:
                plan.actions.append(Action(CREATE, asset.relpath, "", asset.content, new_digest))
            elif on_disk == new_digest and asset.relpath in pending:
                # Manifestoda "yazılmak üzere" diye kayıtlı ve içerik yazacağımızla
                # birebir aynı: yarıda kesilmiş kurulumumuzdan kalan KENDİ dosyamız.
                # (Günlükte olmayan, önceden var olan özdeş bir dosya sahiplenilmez:
                # o kullanıcınındır ve kaldırmada silinmemelidir.)
                plan.actions.append(Action(UNCHANGED, asset.relpath, "interrupted write adopted",
                                           digest=new_digest))
            else:
                plan.actions.append(
                    Action(CONFLICT, asset.relpath, "file exists and is not managed by AgentNexus")
                )
        elif on_disk is None:
            plan.actions.append(Action(CREATE, asset.relpath, "was missing", asset.content, new_digest))
        elif on_disk == new_digest:
            # Kayıtlı özetten farklı olsa da hedef içerikle aynı: yarıda kesilmiş bir
            # yükseltmede dosya yazılmış ama manifesto güncellenememiş.
            plan.actions.append(Action(UNCHANGED, asset.relpath, digest=new_digest))
        elif on_disk != recorded[asset.relpath]:
            plan.actions.append(
                Action(PRESERVE, asset.relpath, "modified by user; not overwritten", digest=on_disk)
            )
        elif on_disk == new_digest:
            plan.actions.append(Action(UNCHANGED, asset.relpath, digest=new_digest))
        else:
            plan.actions.append(
                Action(UPDATE, asset.relpath, "", asset.content, new_digest, expected=on_disk)
            )

    for relpath, digest in sorted(recorded.items()):
        if relpath in rendered_paths:
            continue
        plan.actions.append(_plan_removal(adapter, target_dir, relpath, digest, REMOVE_STALE))
    return plan


def _plan_removal(
    adapter: ProviderAdapter, target_dir: Path, relpath: str, digest: str, kind: str
) -> Action:
    if not adapter.owns_path(relpath):
        return Action(PRESERVE, relpath, "outside AgentNexus namespace; left untouched")
    try:
        path = safe_join(target_dir, relpath)
    except UnsafePathError as exc:
        return Action(PRESERVE, relpath, str(exc))
    on_disk = _current_digest(path)
    if path.is_symlink():
        return Action(PRESERVE, relpath, "path is a symlink; left untouched")
    if on_disk is None:
        return Action(MISSING, relpath, "already absent")
    if on_disk != digest:
        return Action(PRESERVE, relpath, "modified by user; kept")
    return Action(kind, relpath, expected=on_disk)


def plan_uninstall(adapter: ProviderAdapter, target_dir: Path) -> Plan:
    manifest = load_manifest(target_dir)
    plan = Plan("uninstall", target_dir)
    if manifest is None:
        return plan
    if manifest.provider != adapter.name:
        raise InstallError(
            f"{manifest_path(target_dir)} belongs to provider {manifest.provider!r}, "
            f"not {adapter.name!r}"
        )
    plan.profile = manifest.profile
    plan.models = dict(manifest.models)
    for relpath, digest in sorted(manifest.files.items()):
        plan.actions.append(_plan_removal(adapter, target_dir, relpath, digest, REMOVE))
    return plan


def _prune_empty_parents(path: Path, stop: Path) -> None:
    """Yalnızca AgentNexus ad alanındaki boş üst dizinleri siler (örn. skills/nexus-x)."""
    stop = stop.resolve()
    parent = path.resolve().parent
    while parent != stop and stop in parent.parents:
        if parent.name.startswith("nexus-") or parent.name in ("nexus", "agentnexus"):
            try:
                parent.rmdir()
            except OSError:
                return
        else:
            return
        parent = parent.parent


def _still_as_planned(target: Path, action: Action) -> bool:
    try:
        path = safe_join(target, action.relpath)
    except UnsafePathError:
        return False
    if path.is_symlink():
        return False
    return _current_digest(path) == action.expected


def _demote(action: Action, kind: str) -> None:
    action.kind = kind
    action.reason = "changed after planning; skipped"
    action.content = None


def apply_plan(plan: Plan, adapter: ProviderAdapter) -> None:
    target = plan.target_dir
    if plan.operation == "install":
        previous = load_manifest(target)
        # Manifesto her değişiklikten sonra yazılır: süreç yarıda ölürse diskteki
        # dosyalar ile manifesto en fazla tek dosya kadar ayrışır ve bir sonraki
        # `install` kaldığı yerden tamamlar (çakışma ya da "kullanıcı düzenledi"
        # yanlış teşhisi olmadan).
        files: dict[str, str] = dict(previous.files) if previous else {}

        def checkpoint(pending: list[str] | None = None) -> None:
            save_manifest(
                target,
                Manifest(
                    provider=adapter.name,
                    version=__version__,
                    profile=plan.profile,
                    models=plan.models,
                    files=files,
                    pending=pending or [],
                ),
            )

        for action in plan.actions:
            if action.kind in _WRITES and not _still_as_planned(target, action):
                _demote(action, CONFLICT if action.kind == CREATE else PRESERVE)
            if action.kind in _WRITES:
                assert action.content is not None and action.digest is not None
                # Önce niyet günlüğe yazılır, sonra dosya: süreç arada ölürse dosyanın
                # bizim yazdığımız bir dosya olduğu manifestodan bilinir.
                checkpoint(pending=[action.relpath])
                atomic_write_text(safe_join(target, action.relpath), action.content)
                files[action.relpath] = action.digest
            elif action.kind == UNCHANGED:
                assert action.digest is not None
                files[action.relpath] = action.digest
            elif action.kind == PRESERVE and previous and action.relpath in previous.files:
                # Kullanıcının düzenlediği dosyayı sahipliğinden çıkarmıyoruz; orijinal
                # özeti tutuyoruz ki kaldırma sırasında yine "düzenlenmiş" olarak korunsun.
                files[action.relpath] = previous.files[action.relpath]
            elif action.kind == CONFLICT:
                files.pop(action.relpath, None)
            elif action.kind == REMOVE_STALE:
                if not _still_as_planned(target, action):
                    _demote(action, PRESERVE)
                    continue
                path = safe_join(target, action.relpath)
                path.unlink()
                _prune_empty_parents(path, target)
                files.pop(action.relpath, None)
                checkpoint()
            elif action.kind in (MISSING,):
                files.pop(action.relpath, None)
        checkpoint()
        return

    if plan.operation == "uninstall":
        for action in plan.actions:
            if action.kind == REMOVE and not _still_as_planned(target, action):
                _demote(action, PRESERVE)
            if action.kind == REMOVE:
                path = safe_join(target, action.relpath)
                path.unlink()
                _prune_empty_parents(path, target)
        mpath = safe_join(target, MANIFEST_RELPATH)
        if mpath.exists():
            mpath.unlink()
            _prune_empty_parents(mpath, target)
        return

    raise InstallError(f"unknown operation {plan.operation!r}")
