"""Kalıcı görev deposu: kimlik, bağımlılık, öncelik, durum makinesi.

Durum dizininde (`agentnexus.state`: varsayılan olarak proje dışında) anlık
görüntü + yalnız eklenen günlük olarak tutulur. Bu modül AgentNexus'un
**deterministik** katmanıdır: durum geçişleri, bağımlılık grafiği, dosya kapsamı
çakışması, kalite kapısı ve düzeltme sınırı burada kodla zorlanır. Hangi ajanın
seçileceği ve işin nasıl bölüneceği ise skill'lerdeki (prompt) katmanda kalır;
bu modül yalnız sonucu doğrular.
"""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from agentnexus import gates, state
from agentnexus.fsutil import LockTimeout, atomic_write_text, file_lock, safe_join, scope_conflict_key
from agentnexus.memory import MEMORY_DIRNAME
from agentnexus.profiles import READ_ONLY_ROLES, ROLES
from agentnexus.settings import PRIORITIES, SEVERITIES

TASKS_RELPATH = f"{MEMORY_DIRNAME}/tasks.json"
LOCK_RELPATH = f"{MEMORY_DIRNAME}/tasks.lock"
TASKS_SCHEMA = 2          # 1: v0.2.x (tasks.json proje içinde, günlük yok)
KINDS: tuple[str, ...] = ("change", "fix")

PENDING, RUNNING, BLOCKED, REVIEWING, TESTING, COMPLETED, FAILED = (
    "pending", "running", "blocked", "reviewing", "testing", "completed", "failed",
)
STATES: tuple[str, ...] = (PENDING, RUNNING, BLOCKED, REVIEWING, TESTING, COMPLETED, FAILED)
ACTIVE: frozenset[str] = frozenset({RUNNING, REVIEWING, TESTING})

# İzinli geçişler. `completed`a yalnız `complete()` (kalite kapısı) ile, oradan
# dışarıya yalnız gerekçeli `reopen()` ile çıkılır.
TRANSITIONS: dict[str, frozenset[str]] = {
    PENDING: frozenset({RUNNING, BLOCKED, FAILED}),
    RUNNING: frozenset({REVIEWING, TESTING, BLOCKED, FAILED, PENDING}),
    REVIEWING: frozenset({RUNNING, TESTING, FAILED, PENDING}),
    TESTING: frozenset({RUNNING, REVIEWING, FAILED, PENDING}),
    BLOCKED: frozenset({PENDING, FAILED}),
    FAILED: frozenset(),  # yalnız gerekçeli reopen()
    COMPLETED: frozenset(),
}

_PRIORITY_RANK = {p: i for i, p in enumerate(PRIORITIES)}
_ID_RE = re.compile(r"^T-\d{4,}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_GLOB_CHARS = set("*?[")


class TaskError(ValueError):
    """Geçersiz görev işlemi (bilinmeyen kimlik, izinsiz geçiş, döngü...)."""


class ConflictError(TaskError):
    """Görev, çalışan başka bir görevle aynı dosyalara yazacaktı."""


class GateError(TaskError):
    def __init__(self, task_id: str, results: list[gates.GateResult]):
        self.results = results
        failed = "; ".join(f"{r.gate}: {r.detail}" for r in results if r.status == gates.FAIL)
        super().__init__(f"{task_id} cannot be completed: {failed}")


class AttemptBudgetError(TaskError):
    """Bütçesi tükenmiş görev yalnız kullanıcı onayıyla yeniden açılabilir."""


class AttemptLimitError(TaskError):
    """Düzeltme denemesi sınırı aşıldı; görev `failed` yapıldı.

    `commit = True`: işlem bloğu bu istisnada da değişikliği (failed durumunu) yazar.
    """

    commit = True


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    # Mikro saniye korunur: aynı saniyedeki düzeltme ve test koşusu sıralanabilmeli.
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text)


def normalize_role(agent: str | None) -> str | None:
    if agent is None or agent == "":
        return None
    role = agent.removeprefix("nexus-")
    if role not in ROLES:
        raise TaskError(f"unknown agent {agent!r}; expected one of: {', '.join(ROLES)}")
    return role


def normalize_scope(path: str) -> str:
    """Dosya kapsamını karşılaştırılabilir bir dizin/dosya önekine indirger.

    Boş dize "tüm depo" demektir. Glob içeren yollar, ilk glob bileşeninden önceki
    dizine indirgenir (muhafazakâr: gerçekte olduğundan geniş sayılır).
    """
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise TaskError(f"file scope must be relative to the project: {path!r}")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if any(s == ".." for s in parts):
        raise TaskError(f"file scope must not contain '..': {path!r}")
    kept: list[str] = []
    for s in parts:
        if _GLOB_CHARS & set(s):
            break
        kept.append(s)
    if not kept and parts and "/".join(parts) not in ("*", "**", "**/*"):
        # `*.md` ya da `**/*.py` bir dizine indirgenemez; "" (tüm proje) yapmak dar
        # görünen bir kapsamı sessizce sınırsız yapardı.
        raise TaskError(f"file scope {path!r} cannot be reduced to a directory; list files or directories, "
                        "or use '.' for the whole project")
    return "/".join(kept)


def scopes_overlap(a: str, b: str) -> bool:
    # macOS/Windows dosya sistemleri büyük/küçük harfe duyarsızdır: muhafazakâr karşılaştır.
    a, b = scope_conflict_key(a), scope_conflict_key(b)
    if a == "" or b == "" or a == b:
        return True
    return a.startswith(b + "/") or b.startswith(a + "/")


@dataclass
class Task:
    id: str
    title: str
    state: str = PENDING
    agent: str | None = None
    priority: str = "normal"
    description: str = ""
    depends_on: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    key: str | None = None
    significant: bool | None = None
    requires_tests: bool | None = None
    session: str | None = None
    heartbeat_at: str | None = None
    # Tur sayacı: her `start`, düzeltme denemesi ve "changes-requested" kararında
    # artar. Kapılar yalnız GÜNCEL turun kanıtını sayar; böylece reopen/recover
    # sonrası ya da düzeltmeden önceki testler ve onaylar yeniden kullanılamaz.
    epoch: int = 0
    blocked_reason: str = ""
    auto_blocked: bool = False
    # "fix": hata düzeltmesi — tamamlanması için önce başarısız, sonra geçen koşu gerekir.
    kind: str = "change"
    # Bu turda görevi üstlenen YAZAN ajan örneği: {agent_id, agent_type, at, epoch}.
    # Aynı oturumdaki ajanlar oturum kimliğini paylaşır; ajan kimliği onları ayırır.
    claim: dict | None = None
    # Görev çalışma alanı: {mode: "worktree"|"shared", path, branch, base, reason, ...}.
    workspace: dict | None = None
    # Bu görevin gidermeyi üstlendiği, BAŞKA görevlere ait bulgular: ["T-0001:F-3", …].
    # Görev kalite kapılarından geçip tamamlandığında bu bulgular kanıtla birlikte kapatılır.
    fixes: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    attempts: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)

    @property
    def writes(self) -> bool:
        return self.agent is None or self.agent not in READ_ONLY_ROLES

    def write_scopes(self) -> list[str]:
        if not self.writes:
            return []
        scopes = [normalize_scope(f) for f in self.files]
        if scopes:
            return scopes
        if self.agent in MEMORY_ONLY_ROLES:
            # Dosya bildirmeyen tasarım/belge görevi yalnız bellek notlarını yazar;
            # tüm projeyi kilitleyip paralelliği durdurmaz.
            return [f"{MEMORY_DIRNAME}/memory"]
        return [""]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Task":
        if not isinstance(data, dict):
            raise TaskError("task entry must be an object")
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise TaskError(f"task has unknown field(s): {sorted(unknown)}")
        try:
            task = cls(**data)
        except TypeError as exc:
            raise TaskError(f"invalid task entry: {exc}") from exc
        if not isinstance(task.id, str) or not _ID_RE.match(task.id):
            raise TaskError(f"invalid task id {task.id!r}")
        if task.state not in STATES:
            raise TaskError(f"{task.id}: invalid state {task.state!r}")
        if task.priority not in PRIORITIES:
            raise TaskError(f"{task.id}: invalid priority {task.priority!r}")
        if task.kind not in KINDS:
            raise TaskError(f"{task.id}: invalid kind {task.kind!r}")
        for name in ("claim", "workspace"):
            if getattr(task, name) is not None and not isinstance(getattr(task, name), dict):
                raise TaskError(f"{task.id}: field {name!r} must be an object or null")
        normalize_role(task.agent)
        _check_types(task)
        return task


# Dosya bildirmediğinde yalnız `.agentnexus/memory` yazdığı varsayılan roller.
MEMORY_ONLY_ROLES: frozenset[str] = frozenset({"architect", "documentation"})


class OwnershipError(TaskError):
    """Görev başka bir oturuma ait; bu oturum onun üzerinde işlem yapamaz."""


_FIELD_TYPES = {
    "title": str, "description": str, "blocked_reason": str, "created_at": str, "updated_at": str,
    "depends_on": list, "files": list, "attempts": list, "evidence": list, "findings": list, "history": list,
    "fixes": list,
    "auto_blocked": bool,
}
_OPTIONAL_TYPES = {"key": str, "session": str, "heartbeat_at": str, "significant": bool, "requires_tests": bool}


def _check_types(task: Task) -> None:
    """Elle düzenlenmiş dosyada yanlış türler sessizce yanlış anlam kazanmasın."""
    for name, typ in _FIELD_TYPES.items():
        if not isinstance(getattr(task, name), typ):
            raise TaskError(f"{task.id}: field {name!r} must be {typ.__name__}")
    for name, typ in _OPTIONAL_TYPES.items():
        value = getattr(task, name)
        if value is not None and not isinstance(value, typ):
            raise TaskError(f"{task.id}: field {name!r} must be {typ.__name__} or null")
    if isinstance(task.epoch, bool) or not isinstance(task.epoch, int) or task.epoch < 0:
        raise TaskError(f"{task.id}: field 'epoch' must be a non-negative integer")
    for name in ("depends_on", "files"):
        if not all(isinstance(x, str) for x in getattr(task, name)):
            raise TaskError(f"{task.id}: {name!r} must be a list of strings")
    for name in ("attempts", "evidence", "findings", "history"):
        if not all(isinstance(x, dict) for x in getattr(task, name)):
            raise TaskError(f"{task.id}: {name!r} must be a list of objects")


def _conflicting(task: Task, others: list[Task]) -> list[Task]:
    mine = task.write_scopes()
    if not mine:
        return []
    out = []
    for other in others:
        if other.id == task.id:
            continue
        theirs = other.write_scopes()
        if any(scopes_overlap(a, b) for a in mine for b in theirs):
            out.append(other)
    return out


class Board:
    """Bellekteki görev kümesi. Tüm kurallar burada; kalıcılık `TaskStore`da."""

    def __init__(self, tasks: list[Task] | None = None, next_id: int = 1):
        self.tasks: dict[str, Task] = {t.id: t for t in (tasks or [])}
        self.next_id = next_id

    # --- serileştirme -------------------------------------------------------
    def to_data(self) -> dict:
        return {"next_id": self.next_id, "tasks": [t.to_dict() for t in self.tasks.values()]}

    def to_json(self, journal: dict | None = None) -> str:
        data = {"schema": TASKS_SCHEMA, **self.to_data()}
        if journal:
            # Bu anlık görüntünün günlükteki karşılığı; uyuşmazsa günlük esas alınır.
            data["journal"] = {"seq": journal["seq"], "sha": journal["sha"]}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "Board":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TaskError(f"tasks.json is not valid JSON: {exc}") from exc
        return cls.from_data(data)

    @classmethod
    def from_data(cls, data) -> "Board":
        if not isinstance(data, dict) or data.get("schema", TASKS_SCHEMA) not in (1, TASKS_SCHEMA):
            raise TaskError("tasks.json: unsupported schema")
        raw = data.get("tasks")
        if not isinstance(raw, list):
            raise TaskError("tasks.json: 'tasks' must be a list")
        tasks = [Task.from_dict(t) for t in raw]
        ids = [t.id for t in tasks]
        if len(ids) != len(set(ids)):
            raise TaskError("tasks.json: duplicate task ids")
        for t in tasks:
            for dep in t.depends_on:
                if dep not in ids:
                    raise TaskError(f"tasks.json: {t.id} depends on unknown task {dep}")
        next_id = data.get("next_id", 1)
        if not isinstance(next_id, int) or next_id < 1:
            raise TaskError("tasks.json: invalid next_id")
        highest = max((int(t.id[2:]) for t in tasks), default=0)
        board = cls(tasks, max(next_id, highest + 1))
        board._check_acyclic()
        return board

    # --- sorgular -----------------------------------------------------------
    def get(self, task_id: str) -> Task:
        try:
            return self.tasks[task_id]
        except KeyError:
            raise TaskError(f"unknown task {task_id!r}") from None

    def by_key(self, key: str) -> Task | None:
        for t in self.tasks.values():
            if t.key == key:
                return t
        return None

    def active(self) -> list[Task]:
        return [t for t in self.tasks.values() if t.state in ACTIVE]

    def deps_completed(self, task: Task) -> bool:
        return all(self.tasks[d].state == COMPLETED for d in task.depends_on)

    def ready(self) -> list[Task]:
        """Başlatılabilir görevler: pending + tüm bağımlılıkları completed."""
        out = [t for t in self.tasks.values() if t.state == PENDING and self.deps_completed(t)]
        return sorted(out, key=lambda t: (-_PRIORITY_RANK[t.priority], t.id))

    def parallel_batch(self, limit: int | None = None) -> list[Task]:
        """Aynı anda güvenle başlatılabilecek hazır görevler.

        Çalışan görevlerle ve birbirleriyle dosya kapsamı çakışmayanlar seçilir;
        öncelik sırası korunur (açgözlü seçim).
        """
        chosen: list[Task] = []
        busy = self.active()
        for t in self.ready():
            if _conflicting(t, busy + chosen):
                continue
            chosen.append(t)
            if limit is not None and len(chosen) >= limit:
                break
        return chosen

    def topological_order(self) -> list[Task]:
        order: list[Task] = []
        seen: set[str] = set()

        def visit(tid: str) -> None:
            if tid in seen:
                return
            seen.add(tid)
            for dep in self.tasks[tid].depends_on:
                visit(dep)
            order.append(self.tasks[tid])

        for tid in self.tasks:
            visit(tid)
        return order

    def interrupted(self, session: str | None, now: datetime, stale_after: timedelta) -> list[Task]:
        """Kesintiye uğramış görünen aktif görevler: nabzı `stale_after`dan eski olanlar.

        Başka bir oturuma ait ama nabzı taze görev kesinti SAYILMAZ (o oturum hâlâ
        çalışıyor olabilir); `active_elsewhere()` onu ayrıca listeler. Onu
        devralmak açık bir `force` ister.
        """
        return [t for t in self.active() if self._stale(t, now, stale_after)]

    def active_elsewhere(self, session: str | None, now: datetime, stale_after: timedelta) -> list[Task]:
        """Başka bir oturumda, nabzı taze olarak aktif görünen görevler."""
        if session is None:
            return []
        return [t for t in self.active()
                if t.session not in (None, session) and not self._stale(t, now, stale_after)]

    @staticmethod
    def _stale(task: Task, now: datetime, stale_after: timedelta) -> bool:
        beat = task.heartbeat_at or task.updated_at
        return not beat or now - parse_iso(beat) > stale_after

    # --- değişiklikler ------------------------------------------------------
    def _log(self, task: Task, to: str, note: str, session: str | None, now: datetime) -> None:
        task.history.append({"at": iso(now), "from": task.state, "to": to, "note": note, "session": session})
        task.state = to
        task.updated_at = iso(now)

    def _check_acyclic(self) -> None:
        state: dict[str, int] = {}

        def visit(tid: str, path: list[str]) -> None:
            mark = state.get(tid)
            if mark == 1:
                raise TaskError("dependency cycle: " + " -> ".join(path + [tid]))
            if mark == 2:
                return
            state[tid] = 1
            for dep in self.tasks[tid].depends_on:
                visit(dep, path + [tid])
            state[tid] = 2

        for tid in self.tasks:
            visit(tid, [])

    def add(
        self,
        title: str,
        *,
        now: datetime,
        agent: str | None = None,
        priority: str = "normal",
        description: str = "",
        depends_on: list[str] | None = None,
        files: list[str] | None = None,
        key: str | None = None,
        significant: bool | None = None,
        requires_tests: bool | None = None,
        kind: str = "change",
        fixes: list[str] | None = None,
    ) -> tuple[Task, bool]:
        """Görev ekler. Aynı `key` ile görev varsa onu döndürür (created=False)."""
        title = title.strip()
        if not title or "\n" in title or len(title) > 200:
            raise TaskError("title must be a single non-empty line of at most 200 characters")
        if key is not None:
            if not _KEY_RE.match(key):
                raise TaskError(f"invalid key {key!r}")
            existing = self.by_key(key)
            if existing is not None:
                return existing, False
        if priority not in PRIORITIES:
            raise TaskError(f"invalid priority {priority!r}; expected one of: {', '.join(PRIORITIES)}")
        if kind not in KINDS:
            raise TaskError(f"invalid kind {kind!r}; expected one of: {', '.join(KINDS)}")
        deps = list(dict.fromkeys(depends_on or []))
        for dep in deps:
            self.get(dep)
        scopes = [f.strip() for f in (files or []) if f.strip()]
        for f in scopes:
            normalize_scope(f)
        refs = list(dict.fromkeys(fixes or []))
        for ref in refs:
            self._finding_ref(ref)  # görev ve bulgu var mı? (yoksa TaskError)
        task = Task(
            id=f"T-{self.next_id:04d}",
            title=title,
            agent=normalize_role(agent),
            priority=priority,
            description=description,
            depends_on=deps,
            files=scopes,
            key=key,
            significant=significant,
            requires_tests=requires_tests,
            kind=kind,
            fixes=refs,
            created_at=iso(now),
            updated_at=iso(now),
        )
        task.history.append({"at": iso(now), "from": None, "to": PENDING, "note": "created", "session": None})
        self.tasks[task.id] = task
        self.next_id += 1
        self.refresh(now)
        return task, True

    def set_depends(self, task_id: str, depends_on: list[str], now: datetime) -> Task:
        task = self.get(task_id)
        self._require_open(task)
        for dep in depends_on:
            self.get(dep)
            if dep == task_id:
                raise TaskError("a task cannot depend on itself")
        if task.state in ACTIVE:
            unfinished = [d for d in depends_on if self.tasks[d].state != COMPLETED and d not in task.depends_on]
            if unfinished:
                raise TaskError(f"{task_id} is {task.state}; cannot add unfinished dependencies: "
                                + ", ".join(unfinished))
        old = task.depends_on
        task.depends_on = list(dict.fromkeys(depends_on))
        try:
            self._check_acyclic()
        except TaskError:
            task.depends_on = old
            raise
        task.updated_at = iso(now)
        self.refresh(now)
        return task

    def refresh(self, now: datetime) -> list[Task]:
        """Bağımlılığı başarısız/bloklu olan pending görevleri bloklar; düzelenleri açar.

        Kademeli: A failed → B blocked → C blocked. Kararlı hâle gelene dek tekrarlanır.
        """
        changed: list[Task] = []
        while True:
            step = self._refresh_once(now)
            if not step:
                return changed
            changed.extend(step)

    def _refresh_once(self, now: datetime) -> list[Task]:
        changed = []
        for t in self.tasks.values():
            failed = [d for d in t.depends_on
                      if self.tasks[d].state == FAILED
                      or (self.tasks[d].state == BLOCKED and self.tasks[d].auto_blocked)]
            if t.state == PENDING and failed:
                t.blocked_reason = f"dependency failed or blocked: {', '.join(failed)}"
                t.auto_blocked = True
                self._log(t, BLOCKED, t.blocked_reason, None, now)
                changed.append(t)
            elif t.state == BLOCKED and t.auto_blocked and not failed:
                t.blocked_reason = ""
                t.auto_blocked = False
                self._log(t, PENDING, "dependency no longer failed", None, now)
                changed.append(t)
        return changed

    def start(self, task_id: str, *, session: str | None, now: datetime) -> tuple[Task, bool]:
        """Görevi `running` yapar. Aynı oturum zaten çalıştırıyorsa no-op (False).

        Tamamlanmış, başarısız ya da başka oturumda aktif bir görev yeniden
        başlatılmaz: bu, aynı işin iki kez yapılmasını engeller.
        """
        task = self.get(task_id)
        if task.state == COMPLETED:
            raise TaskError(f"{task_id} is already completed; refusing to run it again")
        if task.state in ACTIVE:
            if session is not None and task.session == session:
                task.heartbeat_at = iso(now)
                return task, False
            raise TaskError(
                f"{task_id} is already {task.state} (session {task.session or 'unknown'}); "
                "use 'agentnexus task recover' if that session was interrupted"
            )
        if task.state != PENDING:
            raise TaskError(f"{task_id} is {task.state}; only pending tasks can be started")
        if not self.deps_completed(task):
            open_deps = [d for d in task.depends_on if self.tasks[d].state != COMPLETED]
            raise TaskError(f"{task_id} is waiting for: {', '.join(open_deps)}")
        clash = _conflicting(task, self.active())
        if clash:
            ids = ", ".join(f"{c.id} ({', '.join(c.files) or 'whole project'})" for c in clash)
            raise ConflictError(f"{task_id} would modify files that running task(s) are changing: {ids}")
        task.session = session
        task.heartbeat_at = iso(now)
        task.epoch += 1  # yeni tur: önceki turun testleri ve onayları artık sayılmaz
        self._log(task, RUNNING, "started", session, now)
        return task, True

    def transition(self, task_id: str, to: str, *, note: str = "", session: str | None, now: datetime,
                   force: bool = False) -> Task:
        task = self.get(task_id)
        if to not in STATES:
            raise TaskError(f"unknown state {to!r}")
        if task.state in ACTIVE and not force:
            self._check_owner(task, session)
        if to == COMPLETED:
            raise TaskError("use 'complete' to finish a task; it enforces the quality gates")
        if to == RUNNING and task.state == PENDING:
            return self.start(task_id, session=session, now=now)[0]
        if to not in TRANSITIONS[task.state]:
            raise TaskError(f"{task_id}: transition {task.state} -> {to} is not allowed")
        if to == RUNNING:
            clash = _conflicting(task, self.active())
            if clash:
                raise ConflictError(f"{task_id} conflicts with running task(s): {', '.join(c.id for c in clash)}")
        if to == BLOCKED:
            task.blocked_reason = note or "blocked"
            task.auto_blocked = False
        if to == PENDING:
            task.blocked_reason = ""
            task.auto_blocked = False
            task.session = None
        if to in ACTIVE:
            task.session = session or task.session
            task.heartbeat_at = iso(now)
        self._log(task, to, note, session, now)
        self.refresh(now)
        return task

    def heartbeat(self, task_id: str, *, session: str | None, now: datetime) -> Task:
        task = self.get(task_id)
        if task.state not in ACTIVE:
            raise TaskError(f"{task_id} is not active ({task.state})")
        # Nabız sahipliği DEVRALMAZ: kurtarılıp başka oturumda başlatılmış bir görevi
        # eski ("zombi") oturum nabız atarak geri alamamalı.
        self._check_owner(task, session)
        task.heartbeat_at = iso(now)
        if task.session is None:
            task.session = session
        return task

    def _check_owner(self, task: Task, session: str | None) -> None:
        """Aktif görev üzerinde yalnız sahibi olan oturum işlem yapabilir.

        Oturumsuz çağrı (kullanıcının kendi terminali) engellenmez. Aynı Claude Code
        oturumundaki tüm ajanlar aynı oturum kimliğini paylaşır; CLI onları ayırt edemez.
        """
        if task.session and session and task.session != session:
            raise OwnershipError(
                f"{task.id} is owned by session {task.session}; this session ({session}) cannot change it. "
                "If that session was interrupted, use 'agentnexus task recover'")

    # --- ajan sahipliği --------------------------------------------------------
    def current_claim(self, task: Task) -> dict | None:
        """Görevin GÜNCEL turundaki sahiplik kaydı (önceki turunki sayılmaz)."""
        claim = task.claim
        return claim if isinstance(claim, dict) and claim.get("epoch") == task.epoch else None

    def claim(self, task_id: str, *, agent_id: str, agent_type: str | None, session: str | None,
              now: datetime) -> tuple[Task, bool]:
        """Görevi bu turda bir YAZAN ajan örneğine bağlar.

        Aynı Claude Code oturumundaki ajanlar oturum kimliğini paylaşır; onları
        ayıran, hook girdisindeki `agent_id`dir. Bir turda bir görevin tek yazarı
        olur: ikinci bir ajan örneği `OwnershipError` alır. Yeni tur (düzeltme
        denemesi, değişiklik isteği, yeniden başlatma) sahipliği serbest bırakır.
        """
        task = self.get(task_id)
        if task.state not in ACTIVE:
            raise TaskError(f"{task_id} is {task.state}; only an active task can be claimed")
        if not agent_id:
            raise TaskError("an agent id is required to claim a task")
        self._check_owner(task, session)
        current = self.current_claim(task)
        if current is not None:
            if current.get("agent_id") != agent_id:
                raise OwnershipError(
                    f"{task.id} is already being worked on by another agent instance in this round "
                    f"({current.get('agent_type') or 'agent'} {str(current.get('agent_id'))[:8]}); a task has one "
                    "writer at a time. Stop and report this to the orchestrator")
            return task, False
        task.claim = {"agent_id": agent_id[:128], "agent_type": agent_type, "at": iso(now), "epoch": task.epoch}
        task.updated_at = iso(now)
        self._touch(task, now)
        return task, True

    def claimed_by(self, agent_id: str) -> list[Task]:
        return [t for t in self.active()
                if (self.current_claim(t) or {}).get("agent_id") == agent_id]

    def set_workspace(self, task_id: str, workspace: dict | None, now: datetime) -> Task:
        task = self.get(task_id)
        task.workspace = workspace
        task.updated_at = iso(now)
        return task

    def record_baseline(self, task_id: str, evidence: dict, now: datetime) -> dict:
        """Göreve başlarken (kod değişmeden) koşulan test: düzeltme görevinin "kırmızı" kanıtı.

        Durumu değiştirmez ve düzeltme sınırına sayılmaz.
        """
        task = self.get(task_id)
        entry = dict(evidence)
        entry.update({"id": self._next_sub_id(task.evidence, "E"), "kind": "baseline", "at": iso(now),
                      "epoch": task.epoch})
        entry.setdefault("started_at", entry["at"])
        task.evidence.append(entry)
        task.updated_at = iso(now)
        return entry

    def record_note(self, task_id: str, kind: str, fields: dict, now: datetime) -> dict:
        """Kapıların okuduğu yardımcı kayıtlar: `integration`, `waiver`."""
        if kind not in ("integration", "waiver"):
            raise TaskError(f"unknown record kind {kind!r}")
        task = self.get(task_id)
        self._require_open(task)
        entry = dict(fields)
        entry.update({"id": self._next_sub_id(task.evidence, "E"), "kind": kind, "at": iso(now),
                      "epoch": task.epoch})
        task.evidence.append(entry)
        task.updated_at = iso(now)
        return entry

    def _touch(self, task: Task, now: datetime) -> None:
        """Her CLI yazımı canlılık kanıtıdır: nabzı tazele."""
        if task.state in ACTIVE:
            task.heartbeat_at = iso(now)

    def _require_open(self, task: Task) -> None:
        if task.state == COMPLETED:
            raise TaskError(f"{task.id} is completed; reopen it first")

    def _next_sub_id(self, items: list[dict], prefix: str) -> str:
        return f"{prefix}-{len(items) + 1}"

    def record_test(self, task_id: str, evidence: dict, *, max_attempts: int, now: datetime,
                    session: str | None = None) -> Task:
        """Koşturulmuş test sonucunu kaydeder; düzeltme döngüsünü kodla sınırlar.

        Görev `running` ise `testing`e geçer. Başarısız bir koşu görevi `failed`
        yapar, eğer:

        - düzeltme denemeleri tükenmişse (`len(attempts) >= max_attempts`) ve bu
          koşu son denemeden sonra başlamışsa — tek sayaç: deneme sayısı; ya da
        - son denemeden bu yana `max_attempts`tan fazla başarısız koşu varsa
          (deneme kaydedilmeden yapılan düzeltmeler de sınırsız olamaz).
        """
        task = self.get(task_id)
        self._require_open(task)
        if task.state not in ACTIVE:
            raise TaskError(f"{task_id} must be running, testing or reviewing to record a test run")
        # Koşu sırasında görev başka oturuma geçmiş olabilir: eski koşu yeni tura yazılmaz.
        self._check_owner(task, session)
        entry = dict(evidence)
        entry.update({"id": self._next_sub_id(task.evidence, "E"), "kind": "test", "at": iso(now),
                      "epoch": task.epoch})
        entry.setdefault("started_at", entry["at"])
        task.evidence.append(entry)
        task.updated_at = iso(now)
        self._touch(task, now)
        if task.state == RUNNING:
            self._log(task, TESTING, f"test run {entry['id']}", task.session, now)
        if entry.get("exit_code") != 0:
            last_attempt = task.attempts[-1]["at"] if task.attempts else ""
            # Son denemeden bu yana BAŞARISIZ koşu sayısı (araya giren geçen bir koşu
                # — ör. başka bir komutla — sayacı sıfırlamaz).
            failing_since = sum(1 for e in task.evidence
                                if e.get("kind") == "test" and e.get("exit_code") != 0
                                and e.get("started_at", e["at"]) > last_attempt)
            reason = ""
            if len(task.attempts) >= max_attempts and entry["started_at"] > last_attempt:
                reason = f"tests still failing after {max_attempts} correction attempt(s)"
            elif failing_since > max_attempts:
                reason = f"{failing_since} failing runs without a recorded correction attempt"
            if reason:
                self._log(task, FAILED, reason, task.session, now)
                self.refresh(now)
        return task

    def record_review(self, task_id: str, *, reviewer: str, verdict: str, summary: str, now: datetime,
                      orchestrator_model: str | None = None, session: str | None = None,
                      user_confirmed: bool = False, fingerprint: str | None = None,
                      user_source: str = "interactive-tty") -> Task:
        """Bir inceleme ya da onay kararı kaydeder.

        * `orchestrator`: yapılandırılmış model ve oturum kimliği saklanır; gerçek
          çalışma modeli sonradan transcript'ten doğrulanır (`approvals.py`).
          Doğrulanana kadar `verified_runtime_model` boştur.
        * `user`: yalnız etkileşimli terminal onayıyla (`user_confirmed`) kabul
          edilir; bir ajanın kullanıcı adına onay yazması reddedilir.
        * `reviewer`/`security`: bildirilen karar kaydedilir; bağımsız ajanın
          son transcript yanıtı doğrulanmadan gerekli inceleme kapısını geçmez.
        """
        task = self.get(task_id)
        self._require_open(task)
        if task.state not in ACTIVE:
            # İş başlamadan (ya da durdurulmuşken) verilen karar hiçbir şeyi incelememiştir.
            raise TaskError(f"{task_id} is {task.state}; a review can only be recorded while the task is active")
        if verdict not in ("approve", "changes-requested"):
            raise TaskError("verdict must be 'approve' or 'changes-requested'")
        reviewer = reviewer.removeprefix("nexus-")
        if not _NAME_RE.match(reviewer):
            raise TaskError(f"invalid reviewer name {reviewer!r}")
        if reviewer == "user" and not user_confirmed:
            raise TaskError("a user approval must be given interactively: run 'agentnexus task approve "
                            f"{task_id}' in your own terminal")
        entry = {
            "id": self._next_sub_id(task.evidence, "E"),
            "kind": "review",
            "task_id": task.id,
            "at": iso(now),
            "epoch": task.epoch,
            "session": session,
            # Karar verilirken kapsamdaki dosyaların içerik özeti (CLI hesaplar).
            "fingerprint": fingerprint,
            "source": "reported",
            "reviewer": reviewer,
            "verdict": verdict,
            "summary": summary.strip()[:2000],
        }
        if reviewer == "orchestrator":
            entry.update({
                # YAPILANDIRILMIŞ model: ajan dosyasındaki değer; çalışma zamanı kanıtı değildir.
                "configured_model": orchestrator_model,
                # Transcript'ten doğrulanınca doldurulur; o zamana dek "doğrulanmamış".
                "verified_runtime_model": None,
                "issuer_agent_type": None,
                "verification_source": None,
                "verified_at": None,
            })
        elif reviewer in ("reviewer", "security"):
            entry.update({"verification_source": None, "verified_at": None,
                          "review_agent_type": None, "review_report_id": None,
                          "verified_review": None, "review_session": None})
        elif reviewer == "user":
            entry.update({"source": "interactive", "verification_source": user_source,
                          "verified_at": iso(now)})
        task.evidence.append(entry)
        task.updated_at = iso(now)
        self._touch(task, now)
        if task.state == RUNNING:
            self._log(task, REVIEWING, f"review by {reviewer}", task.session, now)
        if verdict == "changes-requested":
            # Kod değişecek: önceki testler ve onaylar yeni tur için geçersiz.
            task.epoch += 1
        return task

    def add_scope(self, task_id: str, paths: list[str], now: datetime, session: str | None = None) -> Task:
        """Görevin dosya kapsamını genişletir; aktifse diğer aktif görevlerle çakışamaz.

        Aktif bir görevin kapsamını yalnız onu yürüten oturum (ya da oturumsuz çağrı:
        kullanıcının kendi terminali) genişletebilir.
        """
        task = self.get(task_id)
        self._require_open(task)
        if task.state in ACTIVE:
            self._check_owner(task, session)
        new = [p.strip() for p in paths if p.strip()]
        if not new:
            raise TaskError("no path given")
        for p in new:
            normalize_scope(p)
        old = list(task.files)
        task.files = list(dict.fromkeys(old + new))
        if task.state in ACTIVE:
            clash = _conflicting(task, self.active())
            if clash:
                task.files = old
                raise ConflictError(f"{task_id}: the wider scope would overlap running task(s): "
                                    + ", ".join(c.id for c in clash))
        task.updated_at = iso(now)
        self._touch(task, now)
        return task

    def add_finding(self, task_id: str, *, severity: str, summary: str, agent: str | None, now: datetime) -> dict:
        task = self.get(task_id)
        self._require_open(task)
        if severity not in SEVERITIES:
            raise TaskError(f"invalid severity {severity!r}; expected one of: {', '.join(SEVERITIES)}")
        if not summary.strip():
            raise TaskError("finding summary must not be empty")
        finding = {
            "id": self._next_sub_id(task.findings, "F"),
            "severity": severity,
            "summary": summary.strip()[:2000],
            "agent": agent.removeprefix("nexus-") if agent else None,
            "status": "open",
            "at": iso(now),
            "resolution": "",
        }
        task.findings.append(finding)
        task.updated_at = iso(now)
        self._touch(task, now)
        return finding

    def _finding_ref(self, ref: str) -> tuple[Task, dict]:
        """`T-0001:F-3` → (görev, bulgu)."""
        task_id, sep, finding_id = ref.partition(":")
        if not sep or not _ID_RE.match(task_id) or not re.match(r"^F-\d+$", finding_id):
            raise TaskError(f"invalid finding reference {ref!r}; expected the form T-0001:F-3")
        task = self.get(task_id)
        for f in task.findings:
            if f["id"] == finding_id:
                return task, f
        raise TaskError(f"{task_id} has no finding {finding_id!r}")

    def _corrective_evidence(self, corrective: Task, finding: dict) -> dict:
        """Bir düzeltme görevinin bir bulguyu kapatabilmesi için gereken DOĞRULANMIŞ kanıt.

        Düzeltme görevi kalite kapılarından geçip tamamlanmış ve bulgudan SONRA
        tamamlanmış olmalıdır. Kanıt olarak son geçen (AgentNexus'un koşturduğu) test
        koşusu ve varsa bütünleştirme commit'i kaydedilir.
        """
        if corrective.state != COMPLETED:
            raise TaskError(f"{corrective.id} is {corrective.state}; a finding can only be closed by a corrective "
                            "task that has completed (passed its quality gates)")
        done = next((h["at"] for h in reversed(corrective.history) if h.get("to") == COMPLETED), "")
        if not done or done < finding.get("at", ""):
            raise TaskError(f"{corrective.id} was completed before the finding was recorded; it cannot be its fix")
        tests = [e for e in corrective.evidence if e.get("kind") == "test" and e.get("source") == "executed"
                 and e.get("exit_code") == 0 and e.get("epoch", 0) == corrective.epoch]
        integration = next((e for e in reversed(corrective.evidence) if e.get("kind") == "integration"), None)
        return {"task": corrective.id, "completed_at": done,
                "test": tests[-1]["id"] if tests else None,
                "commit": integration.get("commit") if integration else None}

    def resolve_finding(self, task_id: str, finding_id: str, *, note: str, now: datetime,
                        by: str | None = None) -> dict:
        """Bir bulguyu kapatır.

        Görev açıkken: not yeterlidir (v0.2.x davranışı). Görev TAMAMLANMIŞSA bulgu
        yalnız, kapılardan geçip tamamlanmış bir düzeltme görevi gösterilerek (`by`)
        kapatılabilir; kayda o görevin kimliği ve kanıtı yazılır. Bulgunun kendisi,
        görevin kanıtları ve onayları değişmez; görev geçmişine bir satır eklenir.
        """
        task = self.get(task_id)
        if not note.strip():
            raise TaskError("a resolution note is required")
        finding = next((f for f in task.findings if f["id"] == finding_id), None)
        if finding is None:
            raise TaskError(f"{task_id} has no finding {finding_id!r}")
        evidence = None
        if by is not None:
            if by == task_id:
                raise TaskError("a task cannot be the corrective task for its own finding")
            evidence = self._corrective_evidence(self.get(by), finding)
        elif task.state == COMPLETED:
            raise TaskError(f"{task_id} is completed. Its findings are closed by a later corrective task: add one "
                            f"with '--fixes {task_id}:{finding_id}' (closed automatically when it completes), or "
                            f"name a completed one: 'agentnexus task resolve {task_id} {finding_id} --by T-xxxx "
                            "--note …'")
        if finding.get("status") == "resolved":
            return finding
        finding["status"] = "resolved"
        finding["resolution"] = note.strip()[:2000]
        finding["resolved_at"] = iso(now)
        if evidence is not None:
            finding["resolved_by"] = evidence
            task.history.append({"at": iso(now), "from": task.state, "to": task.state, "session": None,
                                 "note": f"finding {finding_id} resolved by {evidence['task']}"
                                         + (f" (test {evidence['test']})" if evidence["test"] else "")
                                         + (f" (commit {str(evidence['commit'])[:10]})" if evidence["commit"] else "")})
        task.updated_at = iso(now)
        return finding

    def close_linked_findings(self, task_id: str, now: datetime) -> list[str]:
        """Tamamlanan düzeltme görevinin üstlendiği (`fixes`) bulguları kanıtla kapatır."""
        task = self.get(task_id)
        closed = []
        for ref in task.fixes:
            try:
                owner, finding = self._finding_ref(ref)
                if finding.get("status") != "resolved":
                    self.resolve_finding(owner.id, finding["id"], note=f"fixed by {task.id}: {task.title}",
                                         now=now, by=task.id)
                    closed.append(ref)
            except TaskError:
                continue  # bulgu artık yoksa ya da kanıt koşulu sağlanmıyorsa açık kalır
        return closed

    def attempt(self, task_id: str, *, agent: str | None, note: str, max_attempts: int,
                session: str | None, now: datetime) -> Task:
        """Bir düzeltme denemesini kaydeder; sınır doluysa görevi `failed` yapar."""
        task = self.get(task_id)
        self._require_open(task)
        if task.state == FAILED:
            raise AttemptLimitError(f"{task_id} has already failed")
        if task.state not in ACTIVE:
            raise TaskError(f"{task_id} must be active to record a correction attempt")
        self._check_owner(task, session)
        if len(task.attempts) >= max_attempts:
            self._log(task, FAILED, f"correction limit reached ({max_attempts})", session, now)
            self.refresh(now)
            raise AttemptLimitError(
                f"{task_id}: correction limit of {max_attempts} reached; task marked failed. "
                "Report the unresolved failure instead of retrying."
            )
        task.attempts.append({
            "n": len(task.attempts) + 1,
            "at": iso(now),
            "agent": normalize_role(agent),
            "note": note.strip()[:2000],
        })
        task.epoch += 1  # kod değişecek: önceki testler ve onaylar geçersiz
        task.heartbeat_at = iso(now)
        task.updated_at = iso(now)
        if task.state != RUNNING:
            self._log(task, RUNNING, f"correction attempt {len(task.attempts)}", session, now)
        return task

    def complete(self, task_id: str, settings: dict, *, session: str | None, now: datetime,
                 fingerprint: str | None = None, guards_observed: bool | None = None,
                 changed: list[dict] | None = None, scope_root: Path | None = None) -> list[gates.GateResult]:
        """Kalite kapıları geçerse görevi tamamlar.

        `fingerprint`: görevin dosya kapsamının ŞU ANKİ içerik özeti (CLI hesaplar).
        Kanıtlar kaydedilirken alınan özetle aynı değilse kanıt bayattır.
        """
        task = self.get(task_id)
        if task.state == COMPLETED:
            raise TaskError(f"{task_id} is already completed")
        if task.state not in ACTIVE:
            raise TaskError(f"{task_id} is {task.state}; only running, reviewing or testing tasks can complete")
        self._check_owner(task, session)
        if not self.deps_completed(task):
            raise TaskError(f"{task_id} has unfinished dependencies")
        results = gates.evaluate(task, settings, fingerprint, guards_observed, changed, scope_root=scope_root)
        if not gates.passed(results):
            raise GateError(task_id, results)
        task.session = None
        self._log(task, COMPLETED, "quality gates passed", session, now)
        self.close_linked_findings(task.id, now)
        return results

    def fail(self, task_id: str, *, reason: str, session: str | None, now: datetime) -> Task:
        task = self.get(task_id)
        if task.state == COMPLETED:
            raise TaskError(f"{task_id} is completed; reopen it first")
        if not reason.strip():
            raise TaskError("a reason is required")
        self._log(task, FAILED, reason.strip(), session, now)
        self.refresh(now)
        return task

    def reopen(self, task_id: str, *, reason: str, session: str | None, now: datetime,
               max_attempts: int | None = None, user_confirmed: bool = False) -> Task:
        """Tamamlanmış ya da başarısız görevi `pending`e alır (yeni tur `start`ta başlar).

        Düzeltme bütçesini tüketmiş bir görev yalnız kullanıcının etkileşimli
        onayıyla yeniden açılır ve bütçe o zaman sıfırlanır; aksi hâlde her
        `reopen` sınırsız ek deneme anlamına gelirdi.
        """
        task = self.get(task_id)
        if task.state not in (COMPLETED, FAILED):
            raise TaskError(f"{task_id} is {task.state}; only completed or failed tasks can be reopened")
        if not reason.strip():
            raise TaskError("a reason is required to reopen a task")
        note = f"reopened: {reason.strip()}"
        if task.state == FAILED and max_attempts is not None and len(task.attempts) >= max_attempts:
            if not user_confirmed:
                raise AttemptBudgetError(
                    f"{task_id} used its whole correction budget ({len(task.attempts)}/{max_attempts}). "
                    f"Reopening it grants a new budget and must be decided by the user: run 'agentnexus task "
                    f"reopen {task_id} --reason …' in your own terminal")
            note += f" (by the user; correction budget reset after {len(task.attempts)} attempt(s))"
            task.history.append({"at": iso(now), "from": task.state, "to": task.state, "session": session,
                                 "note": f"previous attempts archived: {json.dumps(task.attempts)[:1500]}"})
            task.attempts = []
        task.session = None
        task.claim = None
        self._log(task, PENDING, note, session, now)
        self.refresh(now)
        return task

    def recover(self, task_ids: list[str], *, session: str | None, now: datetime) -> list[Task]:
        """Kesintiye uğramış aktif görevleri `pending`e döndürür.

        Kanıtlar, bulgular ve deneme sayısı korunur; böylece bir sonraki oturum
        önceki işi doğrulayıp tekrar etmeden devam edebilir.
        """
        out = []
        for tid in task_ids:
            task = self.get(tid)
            if task.state not in ACTIVE:
                raise TaskError(f"{tid} is {task.state}; only active tasks can be recovered")
            previous = task.session
            task.session = None
            task.claim = None
            task.heartbeat_at = None
            self._log(task, PENDING, f"recovered after interruption (was {task.state}, session {previous})",
                      session, now)
            out.append(task)
        self.refresh(now)
        return out


class TaskStore:
    """Görev durumu için kilitli, günlüklü, atomik okuma-yazma.

    Her işlem: kilit al → (gerekirse v0.2.x durumunu taşı) → oku → değiştir →
    günlüğe ekle (fsync) → anlık görüntüyü atomik yaz. Çökme hangi adımda
    olursa olsun günlük esastır: anlık görüntü geride ya da bozuksa günlükten
    yeniden üretilir; günlüğün yarım kalmış son satırı yok sayılır.

    Kilit işletim sistemi düzeyindedir (POSIX `fcntl.flock`, Windows
    `msvcrt.locking`): süreç ölürse kendiliğinden bırakılır.
    """

    def __init__(self, project_dir: Path, lock_timeout: float = 10.0):
        self.project_dir = Path(project_dir)
        self.lock_timeout = lock_timeout

    @property
    def dir(self) -> Path:
        return state.state_dir(self.project_dir)

    @property
    def path(self) -> Path:
        return self.dir / state.SNAPSHOT_NAME

    @property
    def journal_path(self) -> Path:
        return self.dir / state.JOURNAL_NAME

    @property
    def legacy_path(self) -> Path:
        return state.legacy_dir(self.project_dir) / "tasks.json"

    def _has_legacy(self) -> bool:
        legacy = self.legacy_path
        return legacy != self.path and legacy.is_file()

    def exists(self) -> bool:
        return self.path.is_file() or self.journal_path.is_file() or self._has_legacy()

    def load(self) -> Board:
        return self._load()[0]

    def _load(self) -> tuple[Board, dict | None, bool]:
        """(pano, günlüğün son kaydı, yeniden-tohumla).

        `yeniden-tohumla`: anlık görüntü günlükten ilerideyse (günlük kaybolmuş ya
        da kesilmiş) sonraki yazım günlüğe TAM bir denetim noktası ekler; aksi
        hâlde günlükten yeniden üretim eksik kalırdı.
        """
        journal = self.journal_path
        last = state.last_record(journal)
        records: list[dict] | None = None
        if last is None and journal.is_file() and journal.stat().st_size:
            records, _ = state.read_journal(journal)  # yarım/bozuk kuyruk: tam zincir denetimi
            last = records[-1] if records else None
        board: Board | None = None
        ref: dict = {}
        snapshot_error: TaskError | None = None
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                board = Board.from_data(data)
                ref = data.get("journal") if isinstance(data.get("journal"), dict) else {}
            except json.JSONDecodeError as exc:
                snapshot_error = TaskError(f"tasks.json is not valid JSON: {exc}")
            except (OSError, UnicodeDecodeError) as exc:
                snapshot_error = TaskError(f"tasks.json could not be read: {exc}")
            except TaskError as exc:
                snapshot_error = exc
        if board is not None and last is not None and ref.get("seq") == last["seq"] \
                and ref.get("sha") == last["sha"]:
            return board, last, False
        if board is not None and last is None:
            return board, None, True  # günlük yok: ilk yazımda tohumlanır
        if last is not None and (board is None or last["seq"] > ref.get("seq", 0)):
            if records is None:
                records, _ = state.read_journal(journal)
            rebuilt = state.replay(records)
            if rebuilt is not None:
                data = {"schema": TASKS_SCHEMA, "next_id": rebuilt["next_id"],
                        "tasks": list(rebuilt["tasks"].values())}
                return Board.from_data(data), records[-1], False
        if board is not None:
            return board, last, True  # anlık görüntü günlükten ileride
        if snapshot_error is not None:
            raise snapshot_error
        if self._has_legacy():
            return Board.from_json(self.legacy_path.read_text(encoding="utf-8")), None, True
        return Board(), None, True

    @contextmanager
    def _lock(self) -> Iterator[None]:
        root = state.legacy_dir(self.project_dir)
        if not root.is_dir():
            raise TaskError(f"{root} not found (run 'agentnexus init')")
        try:
            with state.project_lock(self.project_dir, self.lock_timeout):
                lock = state.ensure_state_dir(self.project_dir) / state.LOCK_NAME
                with file_lock(lock, self.lock_timeout):
                    yield
        except (LockTimeout, state.StateError) as exc:
            raise TaskError(str(exc)) from exc

    def migrate_legacy(self) -> Path | None:
        """v0.2.x durumunu (proje içindeki tasks.json) durum dizinine taşır. Kilit altında çağrılır.

        Önce doğrulanır ve yedeklenir; eski dosyalar SİLİNMEZ, `.agentnexus/legacy/`
        altına alınır. Döndürür: yedek dizini (taşıma yapılmadıysa None).
        """
        if not self._has_legacy() or self.path.is_file() or self.journal_path.is_file():
            return None
        legacy_root = state.legacy_dir(self.project_dir)
        text = self.legacy_path.read_text(encoding="utf-8")
        board = Board.from_json(text)  # bozuksa taşıma yapılmaz; hata olduğu gibi yükselir
        stamp = now_utc().strftime("%Y%m%dT%H%M%S%fZ")
        backup = self.dir / "backups" / f"{stamp}-legacy-v0.2"
        backup.mkdir(parents=True, exist_ok=True)
        moved = []
        for name in ("tasks.json", "guard-state.json", "metrics.jsonl"):
            src = legacy_root / name
            if not src.is_file() or src.is_symlink():
                continue
            data = src.read_bytes()
            (backup / name).write_bytes(data)
            if name != "tasks.json" and not (self.dir / name).exists():
                (self.dir / name).write_bytes(data)
            moved.append(name)
        record = state.append_record(self.journal_path, {
            "op": "migrate", "note": f"imported from {self.legacy_path}", "actor": state.actor(),
            "board": board.to_data()}, None)
        atomic_write_text(self.path, board.to_json(record))
        archive = legacy_root / "legacy"
        try:
            archive.mkdir(exist_ok=True)
            for name in moved:
                os.replace(legacy_root / name, archive / name)
            pointer = legacy_root / "STATE.md"
            if not pointer.exists():
                pointer.write_text(
                    "# AgentNexus state\n\nSince v0.3.0 the task state of this project is kept outside the "
                    f"project directory:\n\n    {self.dir}\n\nThe files of the previous layout were moved to "
                    "`.agentnexus/legacy/` (kept, not deleted). Use `agentnexus state show` to inspect, "
                    "`agentnexus state export` for a copy.\n", encoding="utf-8")
        except OSError:
            pass  # eski dosyalar yerinde kalır; durum dizini artık esastır
        return backup

    def _commit(self, board: Board, before: dict[str, str], before_next: int, last: dict | None,
                reseed: bool, op: str) -> None:
        after = {t.id: json.dumps(t.to_dict(), sort_keys=True, ensure_ascii=False) for t in board.tasks.values()}
        changed = [tid for tid, text in after.items() if before.get(tid) != text]
        removed = [tid for tid in before if tid not in after]
        if not (changed or removed or reseed or board.next_id != before_next) and self.path.is_file():
            return
        record: dict = {"op": op or "update", "actor": state.actor()}
        if reseed or last is None:
            record["board"] = board.to_data()
        else:
            record["tasks"] = [board.tasks[tid].to_dict() for tid in changed]
            record["next_id"] = board.next_id
            if removed:
                record["removed"] = removed
        try:
            last = state.append_record(self.journal_path, record, last)
            if self.journal_path.stat().st_size > state.JOURNAL_ROTATE_BYTES:
                last = state.rotate_journal(self.journal_path, board.to_data(), last)
            atomic_write_text(self.path, board.to_json(last))
        except state.StateError as exc:
            raise TaskError(str(exc)) from exc

    @contextmanager
    def transaction(self, op: str = "") -> Iterator[Board]:
        """Kilit al, oku, değiştir, günlüğe ekle, atomik yaz. İstisna olursa hiçbir şey yazılmaz."""
        with self._lock():
            self.migrate_legacy()
            state.repair_journal(self.journal_path)  # yarım kalmış son satır varsa ayır (silinmez)
            board, last, reseed = self._load()
            before = {t.id: json.dumps(t.to_dict(), sort_keys=True, ensure_ascii=False)
                      for t in board.tasks.values()}
            before_next = board.next_id
            try:
                yield board
            except Exception as exc:
                if getattr(exc, "commit", False):
                    self._commit(board, before, before_next, last, reseed, op)
                raise
            self._commit(board, before, before_next, last, reseed, op)
