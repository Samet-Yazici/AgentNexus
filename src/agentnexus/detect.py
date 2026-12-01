"""Proje algılama: herhangi bir dizinin ne tür bir proje olduğunu belirler. Yazmaz.

Sınıflar:

- ``initialized`` — `.agentnexus/config.json` bulunan proje kökü (alt dizinden
  çağrılınca da üst dizindeki kök bulunur);
- ``empty`` — gizli VCS/OS dosyaları dışında hiçbir şey yok;
- ``new`` — yalnız belge/üst veri dosyaları (README, LICENSE, .gitignore…);
- ``existing`` — kaynak kodu ya da başka içerik var.

Dil veya yığın varsayımı yapılmaz: işaretçi dosyalar (package.json, go.mod…)
yalnız bilgi olarak raporlanır; sınıflandırma onlara dayanmaz.
"""

from __future__ import annotations

import os
from pathlib import Path

from agentnexus.memory import CONFIG_FILENAME, MEMORY_DIRNAME

# Sınıflandırmada sayılmayan, araçların ürettiği gürültü.
_IGNORED_NAMES = frozenset({".git", ".hg", ".svn", ".DS_Store", "Thumbs.db", ".idea", ".vscode", ".claude",
                            MEMORY_DIRNAME})
# Yalnız bunlar varsa proje "new" sayılır.
_META_PREFIXES = ("readme", "license", "licence", "copying", "changelog", "contributing", "code_of_conduct",
                  "authors", "notice", "security")
_META_NAMES = frozenset({".gitignore", ".gitattributes", ".editorconfig"})
# Bilgi amaçlı yığın işaretçileri (sınıflandırmayı etkilemez).
_MARKERS = ("package.json", "pyproject.toml", "setup.py", "requirements.txt", "go.mod", "Cargo.toml",
            "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "CMakeLists.txt",
            "Makefile", "mix.exs", "pubspec.yaml", "Package.swift", "deno.json", "project.clj",
            "stack.yaml", "dune-project", "Dockerfile")
_SCAN_LIMIT = 2000  # büyük depolarda tüm ağacı gezmeyiz


def _is_meta(name: str) -> bool:
    lower = name.lower()
    return name in _META_NAMES or lower.startswith(_META_PREFIXES)


def find_project_root(start: Path) -> Path | None:
    """`start` ya da bir üst dizinde AgentNexus kökü arar (ev dizinine/köke çıkmadan)."""
    # Görev worktree'sinin içinden çağrıldıysa asıl projeye çık: worktree, izlenen
    # `.agentnexus/` dosyalarının kopyasını taşıyabilir ve yanlış kök gibi görünür.
    from agentnexus.state import canonical_root
    start = canonical_root(start)
    home = Path.home().resolve()
    for candidate in (start, *start.parents):
        if candidate == home or candidate.parent == candidate:
            break
        if (candidate / MEMORY_DIRNAME / CONFIG_FILENAME).is_file():
            return candidate
    return None


def belongs_to_project(path: Path, project_root: Path) -> bool:
    """Alt dizin ve görev worktree'si kabul edilir; iç içe bağımsız proje edilmez.

    Henüz başlatılmamış test/keşif köklerinde de fiziksel dizin sınırı korunur.
    Bu kontrol dosya erişimini sandbox'a dönüştürmez.
    """
    from agentnexus.state import canonical_root
    try:
        root = canonical_root(project_root)
        candidate = canonical_root(path)
        candidate.relative_to(root)
        owner = find_project_root(candidate)
        return owner is None or owner == root
    except (ValueError, OSError):
        return False


def _git_root(start: Path) -> Path | None:
    start = start.resolve()
    home = Path.home().resolve()
    for candidate in (start, *start.parents):
        if candidate == home or candidate.parent == candidate:
            break
        if (candidate / ".git").exists():
            return candidate
    return None


def temporary_workspace(path: Path) -> dict | None:
    """Yol, kalıcı olmayan bir çalışma alanında mı? {kind, reason} ya da None.

    * `desktop-scratch`: Claude Desktop'ın bir sohbet için açtığı geçici çalışma dizini
      (`…/Claude/scratch-workspaces/…`). Uygulama bu dizinleri kendisi yönetir ve
      temizleyebilir; kalıcı bir proje için uygun yer değildir.
    * `system-temp`: işletim sisteminin geçici dizini (yeniden başlatmada silinebilir).
    """
    import tempfile
    resolved = Path(path).resolve()
    parts = [p.casefold() for p in resolved.parts]
    for i, part in enumerate(parts[:-1]):
        if part == "scratch-workspaces" and i > 0 and "claude" in parts[i - 1]:
            return {"kind": "desktop-scratch",
                    "reason": "this is a temporary scratch workspace of the Claude desktop app: it is tied to one "
                              "conversation and managed (and possibly cleaned up) by the app, so a project created "
                              "here is hard to find again and may not persist"}
    for root in {tempfile.gettempdir(), "/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp"}:
        try:
            resolved.relative_to(Path(root).resolve())
        except (ValueError, OSError):
            continue
        return {"kind": "system-temp",
                "reason": "this is inside the system's temporary directory, which may be cleared on restart"}
    return None


def detect(start: Path) -> dict:
    start = Path(start).resolve()
    root = find_project_root(start)
    initialized = root is not None
    if root is None:
        root = _git_root(start) or start
    home = Path.home().resolve()
    refuse = None
    if root == home:
        refuse = "this is your home directory; open a project directory instead"
    elif root.parent == root:
        refuse = "this is the filesystem root; open a project directory instead"

    entries = []
    content_files = meta_files = 0
    try:
        entries = sorted(os.listdir(root))
    except OSError as exc:
        refuse = refuse or f"cannot read directory: {exc}"
    visible = [e for e in entries if e not in _IGNORED_NAMES]
    for name in visible:
        if _is_meta(name) and (root / name).is_file():
            meta_files += 1
        else:
            content_files += 1

    if initialized:
        kind = "initialized"
    elif not visible:
        kind = "empty"
    elif content_files == 0:
        kind = "new"
    else:
        kind = "existing"

    file_count = 0
    if kind in ("existing", "initialized"):
        for _dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _IGNORED_NAMES and d not in (
                "node_modules", ".venv", "venv", "__pycache__", "target", "build", "dist", "vendor")]
            file_count += len(filenames)
            if file_count >= _SCAN_LIMIT:
                break

    claude_dir = root / ".claude"
    return {
        "project_root": str(root),
        "started_in": str(start),
        "kind": kind,
        "initialized": initialized,
        "refuse_reason": refuse,
        "git": (root / ".git").exists(),
        # Kalıcı olmayan çalışma alanı uyarısı (yoksa null). `/nexus` kalıcı bir uygulama
        # kurmadan önce bunu kullanıcıya açıklar ve kalıcı bir dizin seçmesine izin verir.
        "temporary_workspace": temporary_workspace(root),
        "markers": [m for m in _MARKERS if (root / m).exists()],
        "top_level_entries": len(visible),
        "file_count": file_count if file_count < _SCAN_LIMIT else f">={_SCAN_LIMIT}",
        # Korunacak kullanıcı yapılandırması: bilgi amaçlı, asla değiştirilmez.
        "user_claude_config": {
            "CLAUDE.md": (root / "CLAUDE.md").is_file() or (claude_dir / "CLAUDE.md").is_file(),
            "agents": sorted(p.name for p in (claude_dir / "agents").glob("*.md")
                             if not p.name.startswith("nexus-")) if (claude_dir / "agents").is_dir() else [],
            "skills": sorted(p.name for p in (claude_dir / "skills").iterdir()
                             if p.is_dir() and p.name != "nexus" and not p.name.startswith("nexus-"))
            if (claude_dir / "skills").is_dir() else [],
            "settings": (claude_dir / "settings.json").is_file() or (claude_dir / "settings.local.json").is_file(),
        },
    }
