"""Dosya sistemi yardımcıları: özet, atomik yazma, yol sınırlama."""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path


class UnsafePathError(ValueError):
    """Hedef dizinin dışına çıkan ya da sembolik bağ üzerinden geçen yol."""


def sha256_bytes(data: bytes) -> str:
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
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".agentnexus-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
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
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
