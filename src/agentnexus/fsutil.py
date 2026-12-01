"""Dosya sistemi yardımcıları: özet, atomik yazma, yol sınırlama."""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from typing import Iterator
from pathlib import Path


def scope_conflict_key(path: str) -> str:
    """Çakışmada muhafazakâr anahtar; bu eşitlik yazma izni VERMEZ."""
    import unicodedata
    return "/".join(unicodedata.normalize("NFC", p).casefold().rstrip(" .") for p in path.split("/"))


def scope_contains(path: str, scope: str, root: Path | None = None) -> bool:
    """Kapsam öneki ya birebirdir ya da dosya sisteminde doğrulanmış bir alias'tır.

    NFC/NFD veya harf farkı tek başına yetki sağlamaz: Linux'ta ve harf
    duyarlı macOS disklerinde bu adlar farklı dosyalar olabilir.
    """
    if scope == "" or path == scope or path.startswith(scope + "/"):
        return True
    if root is None:
        return False
    prefix = "/".join(path.split("/")[:len(scope.split("/"))])
    if scope_conflict_key(prefix) != scope_conflict_key(scope):
        return False
    try:
        return (root / prefix).samefile(root / scope)
    except (OSError, ValueError):
        return False


class UnsafePathError(ValueError):
    """Hedef dizinin dışına çıkan ya da sembolik bağ üzerinden geçen yol."""


def sha256_bytes(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def safe_join(root: Path, relpath: str) -> Path:
    """`root` altındaki `relpath` yolunu döndürür; dışarı taşarsa hata verir.

    Mutlak yollar, `..` bileşenleri ve yol üzerindeki sembolik bağlar reddedilir;
    böylece kurulum yalnızca hedef dizinin içine yazabilir.
    """
    rel = Path(relpath)
    if rel.is_absolute() or rel.drive or any(part == ".." for part in rel.parts):
        raise UnsafePathError(f"unsafe relative path: {relpath!r}")
    root_resolved = root.resolve()
    candidate = root_resolved / rel
    # Yol üzerindeki her bileşeni kontrol et: hiçbiri sembolik bağ olmamalı.
    current = root_resolved
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise UnsafePathError(f"refusing to follow symlink: {current}")
    try:
        candidate.resolve().relative_to(root_resolved)
    except ValueError as exc:
        raise UnsafePathError(f"path escapes target directory: {relpath!r}") from exc
    return candidate


def atomic_write_text(path: Path, text: str) -> None:
    """Metni geçici dosyaya yazıp `os.replace` ile yerine koyar."""
    import tempfile  # tembel: hook süreçlerinin çoğu hiç yazmaz
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".agentnexus-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())  # yeniden adlandırmadan önce içerik diske insin
            except OSError:
                pass
        # Windows'ta eşzamanlı bir okuyucu hedefi açık tutuyorsa os.replace kısa
        # süre PermissionError verebilir: birkaç kez yeniden dene.
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 19:
                    raise
                time.sleep(0.05)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _fsync_dir(directory: Path) -> None:
    """Yeniden adlandırmanın kendisini diske indir (POSIX). Windows'ta dizin açılamaz: atlanır."""
    if os.name != "posix":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class LockTimeout(TimeoutError):
    """Kilit süresinde alınamadı."""


if os.name == "nt":  # pragma: no cover - Windows'ta CI kapsar
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def file_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """İşletim sistemi düzeyinde özel kilit (POSIX `flock`, Windows `msvcrt.locking`).

    Kilit dosyası kalıcıdır ve silinmez; süreç ölürse işletim sistemi kilidi
    bırakır, bu yüzden "bayat kilidi temizle" mantığına — ve yarışlarına — gerek yoktur.
    """
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags, 0o644)
    except OSError as exc:
        raise LockTimeout(f"cannot open lock file {path}: {exc}") from exc
    deadline = time.monotonic() + timeout
    try:
        while not _try_lock(fd):
            if time.monotonic() > deadline:
                raise LockTimeout(f"timed out waiting for {path}; another agentnexus process holds it")
            time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
