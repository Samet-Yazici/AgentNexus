"""Görev çalışma alanları: görev başına git worktree, görev dalı, bütünleştirme dalı.

Model::

    kullanıcının dalı (ör. main) ── asla doğrudan yazılmaz; yalnız ileri-sarma (ff) ile güncellenir
    agentnexus/integration ─────── doğrulanmış görevlerin tek tek (squash) birleştiği dal
    agentnexus/<görev>   ─────── görevin kalıcı dalı; `.agentnexus/worktrees/<görev>` içinde açık

Bir dal aynı anda yalnız bir worktree'de açılabilir: iki ajan aynı görevin dalını
aynı anda tutamaz (git'in kendi kuralı).

Dürüst sınırlar:

* Worktree bir güvenlik sandbox'ı DEĞİLDİR. Ajanın kabuğu başka dizinlere de
  yazabilir; burada sağlanan, işlerin birbirine karışmaması ve bütünleşen
  sonucun gerçek fark üzerinden denetlenebilmesidir.
* Kullanıcının commit'lenmemiş değişikliklerine dokunulmaz: worktree'ler commit'ten
  üretilir, kullanıcının dalı yalnız `git merge --ff-only` ile güncellenir (git,
  yerel değişikliklerin üzerine yazacaksa işlemi kendisi reddeder).
* AgentNexus'un commit'leri ayrı ve açıkça belirtilmiş bir kimlikle atılır; imza
  ve kullanıcı hook'ları bu commit'lerde devre dışıdır.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from agentnexus import state
from agentnexus.memory import MEMORY_DIRNAME

# Test ve derleme araçlarının ürettiği, commit'lenmemesi gereken önbellekler. Proje
# bunları `.gitignore` ile zaten yok sayıyorsa etkisizdir; saymıyorsa (ör. ajanların
# sıfırdan kurduğu proje) görev commit'lerine ve "değişti mi?" denetimine girmezler.
ARTIFACT_GLOBS: tuple[str, ...] = (
    "**/__pycache__/**", "**/*.pyc", "**/*.pyo", "**/.pytest_cache/**", "**/.mypy_cache/**", "**/.ruff_cache/**",
    "**/.tox/**", "**/.nox/**", "**/.coverage", "**/.coverage.*", "**/htmlcov/**", "**/*.egg-info/**",
    "**/node_modules/**", "**/.DS_Store", "**/Thumbs.db", "**/.gradle/**", "**/.venv/**",
)

BRANCH_PREFIX = "agentnexus/"
INTEGRATION_BRANCH = BRANCH_PREFIX + "integration"
INTEGRATION_DIRNAME = "_integration"
GIT_TIMEOUT = 120


class WorkspaceError(ValueError):
    """Çalışma alanı işlemi yapılamadı (git yok, depo uygun değil, beklenmeyen git hatası)."""


class IntegrationConflict(WorkspaceError):
    def __init__(self, task_id: str, paths: list[str]):
        self.paths = paths
        shown = ", ".join(paths[:10]) + (" …" if len(paths) > 10 else "")
        super().__init__(f"{task_id} conflicts with work already integrated ({shown or 'see git output'})")


def available() -> bool:
    return shutil.which("git") is not None


def _identity_env(settings: dict | None) -> dict:
    ws = (settings or {}).get("workspace") or {}
    name = ws.get("commit_name") or "AgentNexus"
    email = ws.get("commit_email") or "agentnexus@users.noreply.invalid"
    return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}


def git(cwd: Path, *args: str, check: bool = True, settings: dict | None = None,
        timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    """git'i AgentNexus'un sabit ayarlarıyla çalıştırır.

    Kullanıcı hook'ları, imzalama, fsmonitor ve sayfalayıcı devre dışıdır: AgentNexus'un
    kendi commit/merge işlemleri kullanıcı ortamındaki betikleri çalıştırmasın ve
    parola istemiyle takılmasın.
    """
    exe = shutil.which("git")
    if exe is None:
        raise WorkspaceError("git is not installed or not on PATH")
    no_hooks = str(state.user_dir() / "no-git-hooks")  # var olmayan dizin: hiçbir hook bulunmaz
    command = [exe, "-c", f"core.hooksPath={no_hooks}", "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false",
               "-c", "tag.gpgsign=false", "-c", "core.quotepath=false", "-c", "advice.detachedHead=false",
               "-c", "core.longpaths=true", "-c", "gc.auto=0", "--no-pager", *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_EDITOR": "true", **_identity_env(settings)}
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)  # çağıran ortamın (ör. bir git hook'unun) depo seçimi bize sızmasın
    try:
        out = subprocess.run(command, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(f"git {args[0]} timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise WorkspaceError(f"could not run git: {exc}") from exc
    if check and out.returncode != 0:
        detail = (out.stderr or out.stdout).strip().splitlines()
        raise WorkspaceError(f"git {' '.join(args[:3])} failed: {detail[-1] if detail else out.returncode}")
    return out


def _rev(cwd: Path, rev: str) -> str | None:
    out = git(cwd, "rev-parse", "--verify", "-q", rev, check=False)
    value = out.stdout.strip()
    return value if out.returncode == 0 and value else None


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


# --- uygunluk -----------------------------------------------------------------

def content_pathspec(settings: dict | None = None, scopes: list[str] | None = None) -> list[str]:
    """Görev içeriği sayılan yollar: kapsam(lar) − AgentNexus dizini − önbellekler − bağlanan yollar."""
    specs = ["--", *[s or "." for s in (scopes or [""])], f":(exclude){MEMORY_DIRNAME}"]
    ws = (settings or {}).get("workspace") or {}
    for pattern in (*ARTIFACT_GLOBS, *(ws.get("exclude") or [])):
        specs.append(f":(exclude,glob){pattern}")
    for rel in ws.get("link") or []:
        specs.append(f":(exclude){rel}")
    return specs


def unsupported_reason(root: Path) -> str | None:
    """Bu projede görev worktree'leri kullanılamıyorsa nedenini döndürür (None: kullanılabilir)."""
    if not available():
        return "git is not installed"
    if not (root / ".git").exists():
        return "the project is not a git repository"
    top = git(root, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0:
        return "the project is not a git repository"
    if not _same_path(Path(top.stdout.strip()), root):
        return "the project is not the root of its git repository"
    if _rev(root, "HEAD") is None:
        return "the repository has no commit yet"
    if current_branch(root) is None:
        return "the repository is in detached-HEAD state"
    if (root / ".gitmodules").exists():
        return "repositories with submodules are not supported"
    if git(root, "config", "--bool", "core.sparseCheckout", check=False).stdout.strip() == "true":
        return "sparse checkouts are not supported"
    attrs = root / ".gitattributes"
    try:
        if attrs.is_file() and "filter=lfs" in attrs.read_text(encoding="utf-8", errors="replace"):
            return "repositories using Git LFS are not supported"
    except OSError:
        pass
    return None


def worktree_write_blocked(root: Path) -> str | None:
    """Bu süreç `.git/worktrees/` altına yazabiliyor mu? Yazamıyorsa nedenini döndürür.

    Claude Code'un Bash sandbox'ı bu dizine yazmayı yerleşik olarak engeller (ölçüldü:
    2.1.332, macOS — `allowWrite` ile de açılmıyor); `git worktree add` o zaman
    "Operation not permitted" ile başarısız olur. Sandbox'lı bir oturumda görev
    worktree'si oluşturulamaz; görevler proje dizininde çalışır.
    """
    base = root / ".git" / "worktrees"
    probe = base / f".agentnexus-probe-{os.getpid()}"
    try:
        probe.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        return None
    except OSError as exc:
        return (f"this session cannot create git worktrees ({exc.__class__.__name__} writing .git/worktrees — "
                "Claude Code's sandbox protects that directory)")
    try:
        probe.rmdir()
    except OSError:
        pass
    return None


def current_branch(root: Path) -> str | None:
    out = git(root, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    return out.stdout.strip() or None if out.returncode == 0 else None


def dirty_paths(root: Path, scopes: list[str] | None = None, settings: dict | None = None) -> list[str]:
    """Çalışma ağacında (verilen kapsamlarda) commit'lenmemiş yollar; `.agentnexus/` ve önbellekler hariç."""
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
              *content_pathspec(settings, scopes))
    paths: list[str] = []
    entries = out.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if len(entry) > 3:
            paths.append(entry[3:])
            if entry[0] in "RC":
                i += 1  # yeniden adlandırma: sonraki alan eski addır
        i += 1
    return paths


# --- bütünleştirme dalı ---------------------------------------------------------

def worktrees_dir(root: Path) -> Path:
    return state.canonical_root(root) / MEMORY_DIRNAME / state.WORKTREES_DIRNAME


def task_branch(task_id: str) -> str:
    return BRANCH_PREFIX + task_id


def task_path(root: Path, task_id: str) -> Path:
    return worktrees_dir(root) / task_id


def integration_path(root: Path) -> Path:
    return worktrees_dir(root) / INTEGRATION_DIRNAME


def _ensure_worktrees_dir(root: Path) -> Path:
    directory = worktrees_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if not ignore.exists():
        # Kendi kendini yok sayan dizin: kullanıcının .gitignore dosyasına dokunulmaz.
        ignore.write_text("*\n", encoding="utf-8")
    return directory


def registered(root: Path) -> dict[str, dict]:
    """Kayıtlı worktree'ler: yol (normalleştirilmiş) → {path, branch, head}."""
    out = git(root, "worktree", "list", "--porcelain")
    result: dict[str, dict] = {}
    current: dict = {}
    for line in out.stdout.splitlines() + [""]:
        if not line:
            if current.get("path"):
                result[os.path.normcase(os.path.realpath(current["path"]))] = current
            current = {}
        elif line.startswith("worktree "):
            current["path"] = line[len("worktree "):]
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
        elif line.startswith("branch "):
            current["branch"] = line[len("branch "):].removeprefix("refs/heads/")
    return result


def _is_registered(root: Path, path: Path) -> dict | None:
    """Kayıtlı worktree mi? Sembolik bağ, kayıtlı başka bir dizini (ör. ana kopyayı) gösterse bile sayılmaz."""
    if path.is_symlink() or worktrees_dir(root).is_symlink() or (state.canonical_root(root) / MEMORY_DIRNAME).is_symlink():
        raise WorkspaceError(f"{path} (or a directory above it) is a symbolic link; refusing to use it as an "
                             "AgentNexus worktree")
    return registered(root).get(os.path.normcase(os.path.realpath(str(path))))


def verify_worktree(root: Path, path: Path, branch: str | None = None) -> None:
    """`path` gerçekten AgentNexus'un oluşturduğu, kendi dalındaki bağlı (linked) worktree mi?

    Yıkıcı ya da commit atan her işlemden (reset, clean, add, commit, merge, worktree
    remove) ÖNCE çağrılır. Dizinin yerine ana çalışma kopyasını gösteren bir sembolik
    bağ konmuşsa (ör. bir ajanın kabuk komutuyla), o işlemler kullanıcının
    commit'lenmemiş işini silebilir ya da kullanıcının dalına commit atabilirdi.
    """
    root = state.canonical_root(root)
    expected = worktrees_dir(root) / path.name
    for part in (root / MEMORY_DIRNAME, worktrees_dir(root), expected):
        if part.is_symlink():
            raise WorkspaceError(f"{part} is a symbolic link; refusing to use it as an AgentNexus worktree")
    if os.path.normcase(os.path.abspath(str(path))) != os.path.normcase(os.path.abspath(str(expected))) \
            or not expected.is_dir():
        raise WorkspaceError(f"{path} is not an AgentNexus worktree directory")
    top = git(expected, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0 or not _same_path(Path(top.stdout.strip()), expected):
        raise WorkspaceError(f"{expected} is not the top level of its own git worktree; refusing to touch it")
    git_dir = git(expected, "rev-parse", "--absolute-git-dir", check=False).stdout.strip()
    common = git(expected, "rev-parse", "--git-common-dir", check=False).stdout.strip()
    common_path = Path(common) if Path(common).is_absolute() else expected / common
    if not git_dir or _same_path(Path(git_dir), common_path) or _same_path(expected, root):
        raise WorkspaceError(f"{expected} is the main checkout, not a linked worktree; refusing to touch it")
    if branch is not None and current_branch(expected) != branch:
        raise WorkspaceError(f"{expected} is on '{current_branch(expected)}', expected '{branch}'; refusing to "
                             "touch it")


def _is_link(path: Path) -> bool:
    """Sembolik bağ ya da (Windows) dizin bağlantısı (junction)."""
    if path.is_symlink():
        return True
    try:
        attrs = os.lstat(path).st_file_attributes  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return False
    return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def unlink_shared_paths(workspace: Path, settings: dict | None) -> None:
    """Çalışma alanına bağlanmış yolların BAĞLANTISINI kaldırır (hedefe dokunmadan).

    `git clean` ve `git worktree remove --force` bazı platformlarda bağlantının
    içine girip hedefi (kullanıcının gerçek bağımlılık dizinini) silebilir; bu
    yüzden o komutlardan önce bağlantılar tek tek sökülür.
    """
    for rel in ((settings or {}).get("workspace") or {}).get("link") or []:
        target = workspace / rel
        if not _is_link(target):
            continue
        try:
            if os.name == "nt" and target.is_dir():
                os.rmdir(target)     # junction'ı kaldırır, hedef dizine dokunmaz
            else:
                os.unlink(target)
        except OSError:
            pass


def is_ancestor(root: Path, older: str, newer: str) -> bool:
    return git(root, "merge-base", "--is-ancestor", older, newer, check=False).returncode == 0


def _reset_clean(root: Path, settings: dict | None = None) -> None:
    """Yalnız AgentNexus'un KENDİ bütünleştirme worktree'sinde: yarım kalmış birleştirmeyi geri al.

    Önce dizinin gerçekten o worktree olduğu doğrulanır; değilse hiçbir şey yapılmaz (hata).
    """
    path = integration_path(root)
    verify_worktree(root, path, INTEGRATION_BRANCH)
    unlink_shared_paths(path, settings)
    git(path, "reset", "--hard", "-q", "HEAD")
    git(path, "clean", "-fdq")


def ensure_integration(root: Path, settings: dict | None = None) -> dict:
    """Bütünleştirme dalını ve worktree'sini hazırlar; kullanıcının dalıyla eşitler.

    Döndürür: {branch, path, tip, base_branch, pending} — `pending`: bütünleştirme
    dalında olup kullanıcının dalına henüz uygulanmamış commit sayısı.
    """
    root = state.canonical_root(root)
    base_branch = current_branch(root)
    if base_branch is None or base_branch.startswith(BRANCH_PREFIX):
        raise WorkspaceError("check out your own working branch in the project directory first "
                             f"(current: {base_branch or 'detached HEAD'})")
    user_tip = _rev(root, "HEAD")
    if _rev(root, f"refs/heads/{INTEGRATION_BRANCH}") is None:
        git(root, "branch", INTEGRATION_BRANCH, user_tip)
    path = integration_path(root)
    _ensure_worktrees_dir(root)
    entry = _is_registered(root, path)
    if entry is None:
        git(root, "worktree", "prune")
        if path.exists():
            raise WorkspaceError(f"{path} exists but is not a registered git worktree; move it away")
        git(root, "worktree", "add", "-q", str(path), INTEGRATION_BRANCH)
    elif entry.get("branch") != INTEGRATION_BRANCH:
        verify_worktree(root, path)
        git(path, "checkout", "-q", INTEGRATION_BRANCH)
    _reset_clean(root, settings)
    tip = _rev(path, "HEAD")
    if tip != user_tip:
        if is_ancestor(root, tip, user_tip):
            git(path, "merge", "-q", "--ff-only", user_tip)          # kullanıcı ilerledi, biz gerideyiz
        elif not is_ancestor(root, user_tip, tip):
            merged = git(path, "merge", "-q", "--no-ff", "--no-edit", "--no-verify", "-m",
                         f"Merge {base_branch} into {INTEGRATION_BRANCH}", user_tip, check=False,
                         settings=settings)
            if merged.returncode != 0:
                _reset_clean(root, settings)
                raise WorkspaceError(
                    f"your branch '{base_branch}' and '{INTEGRATION_BRANCH}' have diverged and do not merge "
                    f"cleanly. Apply or discard the pending AgentNexus work yourself (git log {base_branch}.."
                    f"{INTEGRATION_BRANCH}), then retry")
        tip = _rev(path, "HEAD")
    return {"branch": INTEGRATION_BRANCH, "path": str(path), "tip": tip, "base_branch": base_branch,
            "pending": pending_count(root, base_branch)}


def pending_count(root: Path, base_branch: str | None = None) -> int:
    root = state.canonical_root(root)
    base_branch = base_branch or current_branch(root)
    if base_branch is None or _rev(root, f"refs/heads/{INTEGRATION_BRANCH}") is None:
        return 0
    out = git(root, "rev-list", "--count", f"{base_branch}..{INTEGRATION_BRANCH}", check=False)
    try:
        return int(out.stdout.strip() or 0)
    except ValueError:
        return 0


# --- görev çalışma alanı ---------------------------------------------------------

def _link(source: Path, target: Path) -> bool:
    """Bağımlılık dizini gibi izlenmeyen bir yolu çalışma alanına bağlar (kopyalamaz)."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt" and source.is_dir():
            import _winapi  # type: ignore[import-not-found]
            _winapi.CreateJunction(str(source), str(target))
        else:
            os.symlink(source, target, target_is_directory=source.is_dir())
        return True
    except (OSError, AttributeError, ImportError):
        return False


def link_shared_paths(root: Path, workspace: Path, settings: dict | None) -> list[str]:
    linked = []
    for rel in ((settings or {}).get("workspace") or {}).get("link") or []:
        source, target = root / rel, workspace / rel
        if source.exists() and not target.exists() and not target.is_symlink() and _link(source, target):
            linked.append(rel)
    return linked


def create_task_workspace(root: Path, task_id: str, base: str, settings: dict | None = None,
                          fresh: bool = False) -> dict:
    """Görev worktree'sini (yoksa) oluşturur. `fresh`: dal önceki bütünleşmeden kalmışsa tabandan yeniden başlat."""
    root = state.canonical_root(root)
    path = task_path(root, task_id)
    branch = task_branch(task_id)
    _ensure_worktrees_dir(root)
    entry = _is_registered(root, path)
    if entry is None:
        git(root, "worktree", "prune")
        if path.exists():
            raise WorkspaceError(f"{path} exists but is not a registered git worktree; move it away")
        if _rev(root, f"refs/heads/{branch}") is None:
            git(root, "worktree", "add", "-q", "-b", branch, str(path), base)
        elif fresh:
            git(root, "worktree", "add", "-q", "-B", branch, str(path), base)
        else:
            git(root, "worktree", "add", "-q", str(path), branch)
    elif entry.get("branch") != branch:
        raise WorkspaceError(f"{path} is checked out on '{entry.get('branch')}', expected '{branch}'")
    links = link_shared_paths(root, path, settings)
    return {"mode": "worktree", "path": str(path), "branch": branch, "base": base,
            "head": _rev(path, "HEAD"), "links": links}


def is_clean(workspace: Path, settings: dict | None = None) -> bool:
    """Commit'lenmemiş GÖREV içeriği yok mu? (test önbellekleri içerik sayılmaz)"""
    return not dirty_paths(workspace, None, settings)


def checkpoint(workspace: Path, message: str, settings: dict | None = None) -> dict:
    """Çalışma alanındaki değişiklikleri görev dalına commit eder (değişiklik yoksa commit atmaz).

    Yalnız doğrulanmış bir görev worktree'sinde, görevin kendi dalında commit atar.
    """
    root = state.canonical_root(workspace)
    verify_worktree(root, workspace, task_branch(workspace.name))
    git(workspace, "add", "-A", *content_pathspec(settings))
    committed = git(workspace, "diff", "--cached", "--quiet", check=False).returncode != 0
    if committed:
        git(workspace, "commit", "-q", "--no-verify", "-m", message, settings=settings)
    return {"commit": _rev(workspace, "HEAD"), "tree": _rev(workspace, "HEAD^{tree}"), "committed": committed}


def tree_of(root: Path, rev: str) -> str | None:
    return _rev(root, f"{rev}^{{tree}}")


def changed_paths(root: Path, base: str, commit: str) -> list[str]:
    """Görev dalının, bütünleştirme dalından ayrıldığından beri değiştirdiği yollar (`base...commit`)."""
    out = git(root, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
              f"{base}...{commit}")
    return [p for p in out.stdout.split("\0") if p]


def changed_entries(root: Path, base: str, commit: str) -> list[dict]:
    """`changed_paths` gibi, ama durumla: [{path, status}] — A eklendi, M değişti, D silindi."""
    out = git(root, "diff", "--name-status", "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
              f"{base}...{commit}")
    fields = [f for f in out.stdout.split("\0") if f]
    return [{"status": fields[i][:1], "path": fields[i + 1]} for i in range(0, len(fields) - 1, 2)]


def diff_text(root: Path, base: str, commit: str, limit: int) -> str:
    out = git(root, "diff", "--no-ext-diff", "--no-textconv", f"{base}...{commit}", check=False)
    text = out.stdout
    return text if len(text) <= limit else text[:limit] + "\n… diff truncated; read the files directly …\n"


def sync_task_branch(workspace: Path, settings: dict | None = None) -> list[str]:
    """Bütünleştirme dalını görev dalına birleştirir; çakışan yolları döndürür (çözüm ajana kalır)."""
    verify_worktree(state.canonical_root(workspace), workspace, task_branch(workspace.name))
    merged = git(workspace, "merge", "--no-edit", "--no-verify", INTEGRATION_BRANCH, check=False, settings=settings)
    if merged.returncode == 0:
        return []
    out = git(workspace, "diff", "--name-only", "--diff-filter=U", "-z", check=False)
    return [p for p in out.stdout.split("\0") if p] or ["(see git status)"]


def integrate(root: Path, task_id: str, title: str, settings: dict | None = None,
              commit: str | None = None) -> dict:
    """Görev dalını bütünleştirme dalına tek commit olarak (squash) birleştirir.

    Döndürür: {commit, tree, previous, empty}. Çakışmada bütünleştirme dalı eski
    hâline alınır ve `IntegrationConflict` yükselir.
    """
    root = state.canonical_root(root)
    path = integration_path(root)
    _reset_clean(root, settings)
    previous = _rev(path, "HEAD")
    # `commit` verilirse TAM o commit birleştirilir (test edilen içerik), dalın o anki ucu değil.
    merged = git(path, "merge", "--squash", "--no-commit", commit or task_branch(task_id), check=False,
                 settings=settings)
    if merged.returncode != 0:
        out = git(path, "diff", "--name-only", "--diff-filter=U", "-z", check=False)
        paths = [p for p in out.stdout.split("\0") if p]
        _reset_clean(root, settings)
        raise IntegrationConflict(task_id, paths)
    if git(path, "diff", "--cached", "--quiet", check=False).returncode == 0:
        _reset_clean(root, settings)
        return {"commit": previous, "tree": tree_of(path, "HEAD"), "previous": previous, "empty": True}
    git(path, "commit", "-q", "--no-verify", "-m", f"{task_id}: {title}\n\nAgentNexus-Task: {task_id}",
        settings=settings)
    return {"commit": _rev(path, "HEAD"), "tree": tree_of(path, "HEAD"), "previous": previous, "empty": False}


def rollback_integration(root: Path, previous: str, settings: dict | None = None) -> None:
    """Yalnız AgentNexus'un kendi bütünleştirme dalında: doğrulanamayan birleştirmeyi geri al."""
    root = state.canonical_root(root)
    path = integration_path(root)
    verify_worktree(root, path, INTEGRATION_BRANCH)
    unlink_shared_paths(path, settings)
    git(path, "reset", "--hard", "-q", previous)
    git(path, "clean", "-fdq")


def apply_to_user_branch(root: Path, base_branch: str | None) -> dict:
    """Bütünleşen işi kullanıcının dalına uygular: yalnız ileri-sarma, asla zorlamadan.

    Kullanıcının commit'lenmemiş değişikliklerinin üzerine yazılacaksa git işlemi
    kendisi reddeder; o durumda hiçbir şey değişmez ve neden döndürülür.
    """
    root = state.canonical_root(root)
    branch = current_branch(root)
    count = pending_count(root, branch)
    if count == 0:
        return {"applied": False, "pending": 0, "reason": "nothing to apply"}
    if branch is None or (base_branch and branch != base_branch):
        return {"applied": False, "pending": count,
                "reason": f"the project is on '{branch or 'detached HEAD'}', not on '{base_branch}'"}
    out = git(root, "merge", "--ff-only", INTEGRATION_BRANCH, check=False)
    if out.returncode != 0:
        lines = [ln.strip() for ln in (out.stderr or out.stdout).splitlines() if ln.strip()]
        reason = next((ln for ln in lines if "overwritten" in ln or "fast-forward" in ln or "Aborting" in ln),
                      lines[-1] if lines else "git refused the fast-forward")
        return {"applied": False, "pending": count, "reason": reason}
    return {"applied": True, "pending": 0, "applied_commits": count, "head": _rev(root, "HEAD")}


def remove_workspace(root: Path, path: Path, settings: dict | None = None) -> bool:
    """Görev içeriği commit'lenmiş bir worktree'yi kaldırır (dal kalır).

    Commit'lenmemiş GÖREV içeriği varsa dokunulmaz (False). Yalnız test/derleme
    önbellekleri (`ARTIFACT_GLOBS`) kalmışsa worktree onlarla birlikte kaldırılır:
    bunlar yeniden üretilebilir ve görev commit'ine hiç girmemiştir.
    """
    root = state.canonical_root(root)
    try:
        verify_worktree(root, path, task_branch(path.name))
        if dirty_paths(path, None, settings):
            return False
    except WorkspaceError:
        return False
    unlink_shared_paths(path, settings)
    out = git(root, "worktree", "remove", "--force", str(path), check=False)
    return out.returncode == 0
