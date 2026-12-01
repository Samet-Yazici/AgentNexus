"""Yetkili çalışma zamanı durumunun konumu ve günlüğü.

v0.3.0'dan itibaren görev durumu (görevler, günlük, koruyucu izi, ölçümler)
varsayılan olarak proje çalışma alanının DIŞINDA, kullanıcı durum dizininde
tutulur::

    ~/.agentnexus/projects/<proje-kimliği>/
        tasks.json        anlık görüntü (günlükten yeniden üretilebilir)
        journal.jsonl     yalnız eklenen günlük; her kayıt sağlama toplamlıdır
        guard-state.json  koruyucu hook izi
        metrics.jsonl     ölçümler
        backups/          geçiş ve elle alınan yedekler

Neden: görev başına git worktree'leri proje ağacının kopyalarıdır; durum ağacın
içinde olsaydı her kopyada ayrı bir "gerçek" oluşur, `git clean` ya da bir
ajanın dosya düzenlemesi durumu bozabilirdi.

Dürüst sınır: bu bir güvenlik sınırı DEĞİLDİR. Kısıtsız kabuğu olan bir süreç
kullanıcı dizinine de yazabilir. Sağlama toplamı zinciri yalnız kazara
bozulmayı ve yarım yazmayı saptar; imza değildir.

Proje ayarı `state.location = "project"` (ya da `AGENTNEXUS_STATE=project`)
durumu `.agentnexus/` içinde tutar — ör. Claude Code sandbox'ı kullanıcı
dizinine yazmayı engelliyorsa.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from pathlib import Path

from agentnexus.memory import CONFIG_FILENAME, MEMORY_DIRNAME

STATE_DIR_ENV = "AGENTNEXUS_STATE_DIR"   # açık dizin (tek proje; test ve özel kurulumlar)
LOCATION_ENV = "AGENTNEXUS_STATE"        # "user" | "project"
LOCATIONS = ("user", "project")
WORKTREES_DIRNAME = "worktrees"
SNAPSHOT_NAME = "tasks.json"
JOURNAL_NAME = "journal.jsonl"
LOCK_NAME = "tasks.lock"
META_NAME = "project.json"
JOURNAL_ROTATE_BYTES = 8 * 1024 * 1024
LEARNING_DIRNAME = "learning"
LEARNING_LOCK_NAME = "learning.lock"


class StateError(ValueError):
    """Durum dizini okunamıyor/yazılamıyor ya da günlük onarılamayacak kadar bozuk."""


def user_dir() -> Path:
    override = os.environ.get("AGENTNEXUS_USER_DIR")
    return Path(override).expanduser() if override else Path.home() / ".agentnexus"


def canonical_root(project_dir: Path) -> Path:
    """Proje kökü. Bir görev worktree'sinin içindeysek asıl projeye çıkılır.

    `<kök>/.agentnexus/worktrees/<ad>/…` → `<kök>`. Worktree, izlenen
    `.agentnexus/` dosyalarının kopyasını içerebilir; kök asla oradan seçilmez.
    """
    path = Path(project_dir).resolve()
    parts = path.parts
    for i in range(len(parts) - 2):
        if parts[i] == MEMORY_DIRNAME and parts[i + 1] == WORKTREES_DIRNAME:
            return Path(*parts[:i]) if i else path
    return path


def project_id(project_dir: Path) -> str:
    root = canonical_root(project_dir)
    import hashlib
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-.")[:32] or "project"
    digest = hashlib.sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()[:12]
    return f"{slug}-{digest}"


def location(project_dir: Path) -> str:
    env = os.environ.get(LOCATION_ENV, "").strip().lower()
    if env in LOCATIONS:
        return env
    try:
        raw = json.loads((canonical_root(project_dir) / MEMORY_DIRNAME / CONFIG_FILENAME)
                         .read_text(encoding="utf-8"))
        value = (raw.get("state") or {}).get("location")
        if value in LOCATIONS:
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return "user"


def state_dir(project_dir: Path) -> Path:
    explicit = os.environ.get(STATE_DIR_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    root = canonical_root(project_dir)
    if location(root) == "project":
        return root / MEMORY_DIRNAME
    return user_dir() / "projects" / project_id(root)


def legacy_dir(project_dir: Path) -> Path:
    """v0.2.x'in durum dosyalarını tuttuğu yer."""
    return canonical_root(project_dir) / MEMORY_DIRNAME


def ensure_state_dir(project_dir: Path) -> Path:
    """Durum dizinini oluşturur; yazılamıyorsa ne yapılacağını söyleyen hata verir."""
    target = state_dir(project_dir)
    try:
        target.mkdir(parents=True, exist_ok=True)
        meta = target / META_NAME
        if not meta.is_file() and target != legacy_dir(project_dir):
            meta.write_text(json.dumps({"project_path": str(canonical_root(project_dir)),
                                        "created_at": _now()}, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise StateError(_unwritable(target, exc)) from exc
    return target


@contextmanager
def project_lock(project_dir: Path, timeout: float = 10.0):
    """Konumdan bağımsız kilit: yazıcı önce bunu alır, sonra etkin durum yolunu çözer."""
    from agentnexus.fsutil import file_lock, safe_join, UnsafePathError
    root = canonical_root(project_dir)
    if not (root / MEMORY_DIRNAME).is_dir():
        raise StateError(f"{root / MEMORY_DIRNAME} not found (run 'agentnexus init')")
    try:
        with file_lock(safe_join(root, f"{MEMORY_DIRNAME}/state-location.lock"), timeout):
            yield
    except UnsafePathError as exc:
        raise StateError(str(exc)) from exc


@contextmanager
def data_locks(*directories: Path):
    """Konum kilidi altında çağrılır; veri kilitlerinin inode'ları asla taşınmaz."""
    from agentnexus.fsutil import file_lock, safe_join
    with ExitStack() as stack:
        for directory in sorted(set(directories), key=str):
            directory.mkdir(parents=True, exist_ok=True)
            stack.enter_context(file_lock(safe_join(directory, LOCK_NAME)))
            learning_dir = safe_join(directory, LEARNING_DIRNAME)
            learning_dir.mkdir(exist_ok=True)
            stack.enter_context(file_lock(safe_join(learning_dir, LEARNING_LOCK_NAME)))
        yield


def data_files(directory: Path) -> list[Path]:
    """Taşınacak/yedeklenecek veri; kilitler, config ve proje dosyaları hariç."""
    from agentnexus.fsutil import safe_join, UnsafePathError
    names = {SNAPSHOT_NAME, JOURNAL_NAME, "guard-state.json", "metrics.jsonl"}
    names.update(p.name for pattern in ("journal-*.jsonl", "journal.corrupt-*") for p in directory.glob(pattern))
    try:
        learning_dir = safe_join(directory, LEARNING_DIRNAME)
        if learning_dir.is_dir():
            for path in learning_dir.rglob("*"):
                if path.name == LEARNING_LOCK_NAME and path.parent == learning_dir:
                    continue
                safe_join(directory, path.relative_to(directory).as_posix())
                if path.is_file():
                    names.add(path.relative_to(directory).as_posix())
        return sorted((Path(name) for name in names if safe_join(directory, name).is_file()), key=str)
    except UnsafePathError as exc:
        raise StateError(str(exc)) from exc


def _backup_files(source: Path, label: str) -> Path:
    """Çağıran konum ve veri kilitlerini tutar; bozuk kuyruklar da birebir korunur."""
    import shutil
    files = data_files(source)
    if not files:
        raise StateError("nothing to back up (no task or learning state yet)")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = source / "backups" / f"{stamp}-{re.sub(r'[^A-Za-z0-9_-]+', '-', label)[:40]}"
    target.mkdir(parents=True, exist_ok=False)
    for rel in files:
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, target / rel)
    return target


def _unwritable(target: Path, exc: OSError) -> str:
    return (f"cannot write AgentNexus state in {target} ({exc.__class__.__name__}: {exc}). If this session is "
            "sandboxed, either allow that directory in your sandbox settings (see 'agentnexus sandbox-settings') "
            "or keep the state inside the project: run 'agentnexus state location project' in your own terminal")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def actor() -> dict:
    """Bu CLI çağrısını kimin yaptığı — ortamdan (hook'un aktardığı değerler dahil)."""
    out: dict = {}
    for key, names in (("session", ("AGENTNEXUS_SESSION", "CLAUDE_CODE_SESSION_ID")),
                       ("agent_id", ("AGENTNEXUS_AGENT_ID",)), ("agent_type", ("AGENTNEXUS_AGENT_TYPE",))):
        for name in names:
            value = os.environ.get(name, "").strip()
            if value:
                out[key] = value[:128]
                break
    return out


# --- günlük -------------------------------------------------------------------

def _record_sha(record: dict) -> str:
    import hashlib
    body = {k: v for k, v in record.items() if k != "sha"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def iter_journal(path: Path, stats: dict | None = None):
    """Zinciri doğrulayarak akıtır; geçmiş kayıtları bellekte biriktirmez."""
    stats = stats if stats is not None else {}
    stats.update(good=0, count=0, last=None, first_size=0)
    if not path.is_file():
        return
    prev = ""
    with open(path, "rb") as handle:
        for raw in handle:
            if not raw.endswith(b"\n"):
                break
            try:
                record = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                break
            if not isinstance(record, dict) or record.get("sha") != _record_sha(record) \
                    or record.get("prev", "") != prev:
                break
            prev = record["sha"]
            stats["good"] += len(raw)
            stats["count"] += 1
            if stats["count"] == 1:
                stats["first_size"] = len(raw)
            stats["last"] = {"seq": record.get("seq", stats["count"]), "sha": record["sha"]}
            yield record


def read_journal(path: Path) -> tuple[list[dict], int]:
    """Geçerli kayıtlar ve geçerli kısmın bayt uzunluğu.

    Zincir ilk bozuk/yarım satırda biter; sonrası (yarım yazma) yok sayılır ve
    `repair_journal` ile ayrı bir dosyaya alınabilir. Hiçbir şey silinmez.
    """
    stats: dict = {}
    records = list(iter_journal(path, stats))
    return records, stats["good"]


def last_record(path: Path) -> dict | None:
    """Son tam kaydı, dosyanın tamamını ayrıştırmadan okur.

    Kuyruk yarım ya da bozuksa None döner; çağıran o zaman `read_journal` ile
    tam zincir denetimine düşer.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size == 0:
        return None
    with open(path, "rb") as handle:
        window = min(65536, size)
        while True:
            start = max(0, size - window)
            handle.seek(start)
            data = handle.read(size - start)
            if not data.endswith(b"\n"):
                return None
            body = data[:-1]
            cut = body.rfind(b"\n")
            if cut == -1 and start > 0:
                window = min(size, window * 2)
                continue  # satır pencereden uzun: pencereyi büyüt
            try:
                record = json.loads(body[cut + 1:].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
            if isinstance(record, dict) and record.get("sha") == _record_sha(record):
                return record
            return None
    return None


def append_record(path: Path, record: dict, prev: dict | None) -> dict:
    record = dict(record)
    record["seq"] = (prev["seq"] + 1) if prev else int(record.get("seq") or 1)
    record["prev"] = prev["sha"] if prev else ""
    record["at"] = record.get("at") or _now()
    record["sha"] = _record_sha(record)
    line = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with open(path, "ab") as handle:
            handle.write(line)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
    except OSError as exc:
        raise StateError(_unwritable(path.parent, exc)) from exc
    return record


def replay(records: list[dict]) -> dict | None:
    """Kayıtlardan pano sözlüğü üretir: son denetim noktası + sonraki görev güncellemeleri."""
    board: dict | None = None
    for record in records:
        if "board" in record:
            board = {"next_id": record["board"].get("next_id", 1),
                     "tasks": {t["id"]: t for t in record["board"].get("tasks", [])}}
            continue
        if board is None:
            board = {"next_id": 1, "tasks": {}}
        for task in record.get("tasks", []):
            board["tasks"][task["id"]] = task
        for task_id in record.get("removed", []):
            board["tasks"].pop(task_id, None)
        if "next_id" in record:
            board["next_id"] = record["next_id"]
    return board


def repair_journal(path: Path) -> int:
    """Geçersiz kuyruğu `journal.corrupt-<zaman>` dosyasına taşır; taşınan bayt sayısı."""
    stats: dict = {}
    for _ in iter_journal(path, stats):
        pass
    good = stats["good"]
    try:
        size = path.stat().st_size
    except OSError:
        return 0
    if good >= size:
        return 0
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    import shutil
    with open(path, "rb") as handle, (path.parent / f"journal.corrupt-{stamp}").open("wb") as damaged:
        handle.seek(good)
        shutil.copyfileobj(handle, damaged, length=65536)
        damaged.flush()
        os.fsync(damaged.fileno())
    with open(path, "r+b") as handle:
        handle.truncate(good)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    return size - good


def rotate_journal(path: Path, board: dict, prev: dict) -> dict:
    """Büyüyen günlüğü arşivler ve yenisini tam bir denetim noktasıyla başlatır."""
    archive = path.parent / f"journal-{prev['seq']:08d}.jsonl"
    os.replace(path, archive)
    # Sıra numarası arşivin kaldığı yerden sürer: anlık görüntü yazılmadan süreç ölürse yeni
    # günlük (daha büyük sıra numarasıyla) eski anlık görüntünün önüne geçer, tersi değil.
    return append_record(path, {"op": "checkpoint", "note": f"continues {archive.name}", "board": board,
                                "seq": prev["seq"] + 1}, None)


def backup(project_dir: Path, label: str = "manual") -> Path:
    """Anlık görüntü ve günlüğün zaman damgalı kopyası."""
    with project_lock(project_dir):
        src = ensure_state_dir(project_dir)
        with data_locks(src):
            from agentnexus.tasks import TaskStore
            TaskStore(project_dir).migrate_legacy()
            return _backup_files(src, label)
