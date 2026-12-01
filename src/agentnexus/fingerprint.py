"""Görev kapsamının içerik özeti: "kanıt alındığından beri kod değişti mi?"

Kapılar kanıtın tazeliğini yalnız ajanların bildirdiği olaylara (düzeltme
denemesi, değişiklik isteği) bağlarsa, bildirilmeden yapılan bir değişiklik
bayat test ve onayla tamamlanabilir. Bu modül, test koşusu / inceleme / onay
kaydedilirken görevin bildirdiği dosyaların SHA-256 özetini alır; `task
complete` aynı özeti yeniden hesaplar ve fark varsa kanıt sayılmaz.

Sınırlar: yalnız görevin BİLDİRDİĞİ kapsam izlenir; kapsam "tüm proje" ise ve
proje çok büyükse (dosya/bayt sınırı) özet alınmaz ve bu açıkça `None` olarak
kalır. Üretilmiş dosya dizinleri (önbellekler, bağımlılıklar) yok sayılır.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from agentnexus.memory import MEMORY_DIRNAME

IGNORED_DIRS = frozenset({".git", ".hg", ".svn", MEMORY_DIRNAME, ".claude", "__pycache__", ".pytest_cache",
                          ".mypy_cache", ".ruff_cache", ".tox", ".nox", "node_modules", ".venv", "venv", "target",
                          "build", "dist", ".gradle", ".idea", ".vscode", "coverage", "htmlcov", ".next",
                          ".cache"})
IGNORED_SUFFIXES = (".pyc", ".pyo", ".class", ".o", ".log", ".tmp", ".swp")
IGNORED_FILES = frozenset({".DS_Store", "Thumbs.db", ".coverage"})
MAX_FILES = 5000
MAX_BYTES = 200 * 1024 * 1024


class _TooLarge(Exception):
    pass


def _is_link(path: Path) -> bool:
    """Windows junction'ları dahil, içerik ağacının dışına çıkabilen bağlar."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _file_digest(path: Path, budget: dict) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            budget["bytes"] += len(chunk)
            if budget["bytes"] > MAX_BYTES:
                raise _TooLarge
            digest.update(chunk)
    return digest.hexdigest()


def scope_fingerprint(project_dir: Path, scopes: list[str]) -> str | None:
    """Kapsamdaki dosyaların (yol + içerik) özeti; alınamıyorsa None.

    `scopes`: normalleştirilmiş proje-göreli yollar ("" = tüm proje). Boş liste
    (dosya yazmayan görev) → None.
    """
    if not scopes:
        return None
    root = Path(project_dir).resolve()
    budget = {"files": 0, "bytes": 0}
    entries: list[tuple[str, str]] = []
    try:
        for scope in sorted(set(scopes)):
            base = root / scope if scope else root
            # Alt dizini bağ olan bir yol da is_file() ile izlenebilirdi.
            current = root
            for part in Path(scope).parts:
                current = current / part
                if _is_link(current):
                    return None
            if base.is_file():
                budget["files"] += 1
                if budget["files"] > MAX_FILES:
                    raise _TooLarge
                entries.append((scope, _file_digest(base, budget)))
            elif base.is_dir():
                for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                    dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
                    if any(_is_link(Path(dirpath) / d) for d in dirnames):
                        return None
                    for name in sorted(filenames):
                        if name in IGNORED_FILES or name.endswith(IGNORED_SUFFIXES):
                            continue
                        path = Path(dirpath) / name
                        if _is_link(path):
                            return None
                        if not path.is_file():
                            continue
                        budget["files"] += 1
                        if budget["files"] > MAX_FILES:
                            raise _TooLarge
                        entries.append((path.relative_to(root).as_posix(), _file_digest(path, budget)))
            else:
                entries.append((scope, "absent"))
    except (_TooLarge, OSError):
        return None
    digest = hashlib.sha256()
    for rel, value in sorted(entries):
        digest.update(rel.encode("utf-8", "surrogateescape") + b"\0" + value.encode() + b"\n")
    return digest.hexdigest()
