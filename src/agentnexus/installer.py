"""Kurulum ve kaldırma: önce plan, sonra uygulama. Kuru çalışma yalnız plandır."""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from agentnexus import __version__
from agentnexus.fsutil import (UnsafePathError, atomic_write_text, safe_join, sha256_file, sha256_text,
                              file_lock, _fsync_dir, scope_conflict_key)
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
    recovery: str | None = None
    staged: str | None = None


@dataclass
class Plan:
    operation: str  # "install" | "uninstall"
    target_dir: Path
    actions: list[Action] = field(default_factory=list)
    profile: str = ""
    models: dict[str, str] = field(default_factory=dict)
    manifest_digest: str | None = None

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
    plan.manifest_digest = manifest.source_digest if manifest else None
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
            elif on_disk == new_digest and asset.relpath in pending and _pending_matches(manifest, target_dir, asset.relpath, path):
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
    plan.manifest_digest = manifest.source_digest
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


def _pending_matches(manifest: Manifest, target: Path, relpath: str, path: Path) -> bool:
    receipt = manifest.pending_identities.get(relpath)
    if receipt is None:
        return True  # eski v0.3.0 kesintilerinin niyet kaydı; yeni kayıtlar nesne kimliği taşır
    stage = _pending_stage(target, relpath, receipt)
    return stage is not None and stage.samefile(path)


def _pending_stage(target: Path, relpath: str, receipt) -> Path | None:
    if not isinstance(receipt, dict) or not isinstance(receipt.get("stage"), str):
        return None
    rel = Path(receipt["stage"])
    if rel.parent != Path(relpath).parent or not rel.name.startswith(".agentnexus-stage-"):
        return None
    stage = safe_join(target, receipt["stage"])
    if not stage.is_file():
        return None
    info = stage.stat()
    return stage if receipt.get("dev") == info.st_dev and receipt.get("ino") == info.st_ino else None


def _demote(action: Action, kind: str) -> None:
    action.kind = kind
    action.reason = "changed after planning; skipped"
    if action.recovery:
        action.reason += f"; recovery: {action.recovery}"
    action.content = None


def apply_plan(plan: Plan, adapter: ProviderAdapter) -> None:
    from agentnexus.state import user_dir
    key = _target_key(plan.target_dir)
    directory = user_dir() / "install-locks"
    directory.mkdir(parents=True, exist_ok=True)
    with file_lock(safe_join(directory, key + ".lock")):
        previous = load_manifest(plan.target_dir)
        if (previous.source_digest if previous else None) != plan.manifest_digest:
            raise InstallError("installation manifest changed after planning; run the command again")
        if previous and previous.provider != adapter.name:
            raise InstallError("installation belongs to another provider")
        _apply_locked(plan, adapter, previous)


def _target_key(target: Path) -> str:
    # Çakışma anahtarı izin vermez; harf duyarlı diskte ayrı hedefleri de seri yapabilir.
    return sha256_text(scope_conflict_key(os.path.normcase(str(target.resolve()))))


def _take_file(target: Path, action: Action) -> Path | None:
    """Eski inode'u atomik ayır; kilit kullanmayan editörün verisini de silme."""
    from agentnexus.state import user_dir
    path = safe_join(target, action.relpath)
    directory = user_dir() / "install-recovery" / _target_key(target) / uuid.uuid4().hex
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    recovery = safe_join(directory, action.relpath)
    recovery.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(path, recovery)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        # Başka bir diskteki hedef: inode'u kopyalamak geç yazan editörü kaybeder.
        # Aynı dizindeki gizli kurtarma dosyası kalıcı olarak korunur.
        recovery = path.with_name(".agentnexus-recovery-" + uuid.uuid4().hex)
        os.replace(path, recovery)
    _fsync_dir(path.parent)
    _fsync_dir(recovery.parent)
    action.recovery = str(recovery)
    action.reason = f"previous file kept for recovery: {recovery}"
    return recovery


def _restore_file(path: Path, recovery: Path) -> None:
    try:
        os.link(recovery, path, follow_symlinks=False)
        _fsync_dir(path.parent)
    except FileExistsError:
        pass  # yeni kullanıcı dosyasını ezme; kurtarma kopyası da yerinde kalır


def _write_guarded(target: Path, action: Action, before_publish=None) -> bool:
    path = safe_join(target, action.relpath)
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = ".agentnexus-manifest-" if action.relpath == MANIFEST_RELPATH else ".agentnexus-stage-"
    fd, name = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    os.close(fd)
    stage = Path(name)
    recovery = None
    published = False
    try:
        atomic_write_text(stage, action.content)
        if before_publish is not None:
            action.staged = str(stage)
            before_publish(stage)
        path = safe_join(target, action.relpath)
        if action.expected is not None:
            if not _still_as_planned(target, action):
                return False
            recovery = _take_file(target, action)
            if recovery is None:
                return False
            if _current_digest(recovery) != action.expected:
                _restore_file(path, recovery)
                return False
            shutil.copystat(recovery, stage, follow_symlinks=False)
        try:
            # Tam hazırlanmış dosyayı yalnız boş ada yayımla. Kontrol/replace yarışı yoktur.
            os.link(stage, safe_join(target, action.relpath))
            published = True
        except FileExistsError:
            return False
        _fsync_dir(path.parent)
        return True
    except BaseException:
        if recovery is not None:
            _restore_file(path, recovery)
        raise
    finally:
        keep = False
        if before_publish is not None and (published or (path.is_file() and stage.samefile(path))):
            try:
                manifest = load_manifest(target)
                receipt = manifest.pending_identities.get(action.relpath) if manifest else None
                keep = _pending_stage(target, action.relpath, receipt) == stage
            except (OSError, ValueError):
                keep = True
        if not keep:
            stage.unlink(missing_ok=True)


def _finish_stage(target: Path, relpath: str, stage: Path) -> None:
    if not stage.is_file():
        return
    path = safe_join(target, relpath)
    if path.is_file() and stage.samefile(path):
        stage.unlink()
    else:
        _take_file(target, Action(REMOVE, stage.relative_to(target.resolve()).as_posix()))


def _delete_guarded(target: Path, action: Action) -> bool:
    if not _still_as_planned(target, action):
        return False
    path = safe_join(target, action.relpath)
    recovery = _take_file(target, action)
    if recovery is None:
        return False
    if _current_digest(recovery) != action.expected:
        _restore_file(path, recovery)
        return False
    _prune_empty_parents(path, target)
    return True


def _apply_locked(plan: Plan, adapter: ProviderAdapter, previous: Manifest | None) -> None:
    target = plan.target_dir
    if plan.operation == "install":
        # Manifesto her değişiklikten sonra yazılır: süreç yarıda ölürse diskteki
        # dosyalar ile manifesto en fazla tek dosya kadar ayrışır ve bir sonraki
        # `install` kaldığı yerden tamamlar (çakışma ya da "kullanıcı düzenledi"
        # yanlış teşhisi olmadan).
        files: dict[str, str] = dict(previous.files) if previous else {}
        manifest_digest = previous.source_digest if previous else None

        def publish_manifest(path: Path, text: str) -> None:
            nonlocal manifest_digest
            action = Action(UPDATE if manifest_digest else CREATE, MANIFEST_RELPATH,
                            content=text, expected=manifest_digest)
            if not _write_guarded(target, action):
                raise InstallError("manifest changed during installation; user data was preserved" +
                                   (f" (recovery: {action.recovery})" if action.recovery else ""))
            manifest_digest = sha256_text(text)

        def checkpoint(pending: list[str] | None = None, identities: dict | None = None) -> None:
            save_manifest(
                target,
                Manifest(
                    provider=adapter.name,
                    version=__version__,
                    profile=plan.profile,
                    models=plan.models,
                    files=files,
                    pending=pending or [],
                    pending_identities=identities or {},
                ),
                writer=publish_manifest,
            )

        for action in plan.actions:
            if action.kind in _WRITES and not _still_as_planned(target, action):
                _demote(action, CONFLICT if action.kind == CREATE else PRESERVE)
            if action.kind in _WRITES:
                assert action.content is not None and action.digest is not None
                # Önce niyet günlüğe yazılır, sonra dosya: süreç arada ölürse dosyanın
                # bizim yazdığımız bir dosya olduğu manifestodan bilinir.
                def intent(stage):
                    info = stage.stat()
                    checkpoint(pending=[action.relpath], identities={
                        action.relpath: {"dev": info.st_dev, "ino": info.st_ino,
                                         "stage": stage.relative_to(target.resolve()).as_posix()}})
                if _write_guarded(target, action, before_publish=intent):
                    files[action.relpath] = action.digest
                else:
                    was_create = action.kind == CREATE
                    _demote(action, CONFLICT if was_create else PRESERVE)
                    if was_create:
                        files.pop(action.relpath, None)
                checkpoint()
                if action.staged:
                    _finish_stage(target, action.relpath, Path(action.staged))
            elif action.kind == UNCHANGED:
                assert action.digest is not None
                if _current_digest(safe_join(target, action.relpath)) == action.digest:
                    files[action.relpath] = action.digest
                else:
                    _demote(action, PRESERVE)
            elif action.kind == PRESERVE and previous and action.relpath in previous.files:
                # Kullanıcının düzenlediği dosyayı sahipliğinden çıkarmıyoruz; orijinal
                # özeti tutuyoruz ki kaldırma sırasında yine "düzenlenmiş" olarak korunsun.
                files[action.relpath] = previous.files[action.relpath]
            elif action.kind == CONFLICT:
                files.pop(action.relpath, None)
            elif action.kind == REMOVE_STALE:
                if not _delete_guarded(target, action):
                    _demote(action, PRESERVE)
                    continue
                files.pop(action.relpath, None)
                checkpoint()
            elif action.kind in (MISSING,):
                files.pop(action.relpath, None)
        checkpoint()
        if previous:
            for relpath, receipt in previous.pending_identities.items():
                stage = _pending_stage(target, relpath, receipt)
                if stage is None:
                    continue
                _finish_stage(target, relpath, stage)
        return

    if plan.operation == "uninstall":
        for action in plan.actions:
            if action.kind == REMOVE and not _delete_guarded(target, action):
                _demote(action, PRESERVE)
        mpath = safe_join(target, MANIFEST_RELPATH)
        if mpath.exists():
            action = Action(REMOVE, MANIFEST_RELPATH, expected=plan.manifest_digest)
            if not _delete_guarded(target, action):
                _demote(action, PRESERVE)
                plan.actions.append(action)
        return

    raise InstallError(f"unknown operation {plan.operation!r}")
