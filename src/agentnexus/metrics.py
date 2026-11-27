"""Yerel yürütme metrikleri: `.agentnexus/metrics.jsonl` olay günlüğü.

Kural: **ölçülemeyen değer uydurulmaz.** Her alanın bir kaynağı vardır:

| Alan | Kaynak |
|---|---|
| görev süresi | `tasks.json` durum geçmişindeki zaman damgaları |
| yapılandırılmış model | kurulum manifestosu (`agentnexus/manifest.json`) |
| gerçek model, token | yalnız Claude Code oturum transcript'i (`import-session`) |
| ajan çağrısı (bildirilen) | skill'in `metrics invocation` ile kaydı; model/token içermez |

Transcript biçimi Claude Code'un belgelenmiş kararlı bir sözleşmesi değildir.
Ayrıştırıcı bilinmeyen satırları atlar; aradığını bulamazsa alanı `null` bırakır.
Transcript'ten yalnız sayılar ve model adları okunur; mesaj içeriği saklanmaz.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from agentnexus.fsutil import LockTimeout, file_lock, safe_join
from agentnexus.manifest import ManifestError, load_manifest
from agentnexus.memory import MEMORY_DIRNAME, memory_root

METRICS_NAME = "metrics.jsonl"
METRICS_LOCK_NAME = "metrics.lock"


def metrics_path(project_dir: Path) -> Path:
    """Ölçümler durum dizinindedir (varsayılan: proje dışı); bkz. `agentnexus.state`."""
    from agentnexus import state
    return state.state_dir(project_dir) / METRICS_NAME
MAX_MODELS = 8            # bir transcript'ten kaydedilecek en fazla farklı model
MAX_TOKEN_VALUE = 10**12  # bundan büyük sayaç bozuk veri sayılır
TRANSCRIPT_SOURCE = "claude-code-transcript"
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
_SESSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class MetricsError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def record(project_dir: Path, event: str, **fields) -> bool:
    """Bir olay ekler. Proje belleği yoksa hiçbir şey yazmaz (False)."""
    if not memory_root(project_dir).is_dir():
        return False
    path = metrics_path(project_dir)
    entry = {"at": _now(), "event": event}
    entry.update({k: v for k, v in fields.items() if v is not None})
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_APPEND ile tek write: kısa satırlar süreçler arasında bölünmeden eklenir.
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except OSError:
        return False  # ölçüm en iyi çabadır: yazılamayan durum dizini işi durdurmaz
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)
    return True


def load_events(project_dir: Path) -> tuple[list[dict], int]:
    """Olayları ve okunamayan satır sayısını döndürür."""
    path = metrics_path(project_dir)
    if not path.is_file():
        return [], 0
    events, bad = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(item, dict) and "event" in item:
            events.append(item)
        else:
            bad += 1
    return events, bad


def configured_models(project_dir: Path, user_dir: Path | None) -> dict[str, str]:
    """Etkin kurulumun rol→model eşlemesi (proje kapsamı öncelikli)."""
    for target in (Path(project_dir) / ".claude", user_dir):
        if target is None:
            continue
        try:
            manifest = load_manifest(target)
        except (ManifestError, ValueError):
            continue
        if manifest is not None:
            return dict(manifest.models)
    return {}


# --- transcript ayrıştırma --------------------------------------------------

def parse_transcript(path: Path) -> dict:
    """Bir transcript JSONL dosyasından model, token ve süre bilgisi çıkarır."""
    messages: dict[str, dict] = {}
    first = last = None
    skipped = 0
    cwds: set[str] = set()
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("cwd"), str):
                cwds.add(item["cwd"])
            ts = item.get("timestamp")
            if isinstance(ts, str):
                first = ts if first is None or ts < first else first
                last = ts if last is None or ts > last else last
            if item.get("type") != "assistant":
                continue
            msg = item.get("message")
            if not isinstance(msg, dict):
                continue
            # Bir mesaj içerik bloğu başına ayrı satıra yazılabilir ve aynı
            # usage tekrarlanır: mesaj kimliğine göre tekilleştir.
            mid = msg.get("id") or item.get("uuid") or f"line-{len(messages)}"
            messages[mid] = msg
    models: list[str] = []
    usage = {k: 0 for k in USAGE_KEYS}
    usage_seen = False
    for msg in messages.values():
        model = msg.get("model")
        if (isinstance(model, str) and 0 < len(model) <= 100 and not model.startswith("<")
                and model not in models and len(models) < MAX_MODELS):
            models.append(model)
        u = msg.get("usage")
        if isinstance(u, dict):
            for k in USAGE_KEYS:
                v = u.get(k)
                # Yalnız makul, negatif olmayan tamsayılar: biçim değişirse ya da veri
                # bozulursa sayı uydurmak yerine alan atlanır.
                if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_TOKEN_VALUE:
                    usage[k] += v
                    usage_seen = True
    duration = None
    if first and last:
        try:
            duration = round((datetime.fromisoformat(last.replace("Z", "+00:00"))
                              - datetime.fromisoformat(first.replace("Z", "+00:00"))).total_seconds(), 3)
        except ValueError:
            duration = None
    return {
        "messages": len(messages),
        "runtime_models": models,
        "tokens": usage if usage_seen else None,
        "started_at": first,
        "ended_at": last,
        "duration_s": duration,
        "unparsed_lines": skipped,
        "cwds": sorted(cwds),
    }


def _inside(path: str, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def import_transcript(
    project_dir: Path,
    transcript: Path,
    *,
    agent_type: str | None,
    agent_id: str,
    session: str | None,
    configured: dict[str, str] | None = None,
    dry_run: bool = False,
    partial: bool = False,
) -> dict | None:
    """Tek bir alt ajan transcript'ini içe alır.

    Proje yalıtımı: transcript'teki çalışma dizinleri bu projenin dışındaysa
    (başka bir projenin oturumu) hiçbir şey kaydedilmez ve None döner.
    """
    parsed = parse_transcript(transcript)
    cwds = parsed.pop("cwds")
    if not cwds or not all(_inside(c, project_dir) for c in cwds):
        return None
    role = agent_type.removeprefix("nexus-") if agent_type else None
    entry = {
        "event": "agent_invocation",
        "source": TRANSCRIPT_SOURCE,
        "agent": agent_type,
        "agent_id": agent_id,
        "session": session,
        "configured_model": (configured or {}).get(role) if role else None,
        **parsed,
    }
    if partial:
        # Alt ajanın bittiği doğrulanamadı: sayılar eksik olabilir.
        entry["partial"] = True
    if not dry_run:
        record(project_dir, "agent_invocation", **{k: v for k, v in entry.items() if k != "event"})
    return entry


def find_session_dir(session_id: str, projects_dir: Path) -> Path:
    if not _SESSION_RE.match(session_id):
        raise MetricsError(f"invalid session id {session_id!r}")
    matches = [p for p in projects_dir.glob(f"*/{session_id}") if p.is_dir()]
    if not matches:
        raise MetricsError(f"no session directory for {session_id} under {projects_dir}")
    if len(matches) > 1:
        raise MetricsError(f"session id {session_id} is ambiguous under {projects_dir}")
    return matches[0]


def import_session(
    project_dir: Path,
    session_dir: Path,
    *,
    include_all: bool = False,
    configured: dict[str, str] | None = None,
    dry_run: bool = False,
    only_finished: bool = False,
    include_unfinished: bool = False,
) -> list[dict]:
    """Bir oturumun alt ajan transcript'lerini içe alır (tekrar içe alma yapmaz).

    * `only_finished` (hook'lar): yalnız `meta.json`'da `finished: true` olanlar.
    * Elle içe almada: açıkça `finished: false` olanlar atlanır; `include_unfinished`
      ile alınırsa kayıt `partial: true` olarak işaretlenir (yarıda kesilmiş oturum).
    * Okuma-kontrol-yazma bir dosya kilidi altındadır: aynı anda çalışan iki hook
      aynı çağrıyı iki kez kaydedemez.
    """
    sub = session_dir / "subagents"
    if not sub.is_dir():
        raise MetricsError(f"{sub} not found; nothing to import")
    if dry_run or not memory_root(project_dir).is_dir():
        return _import_session_locked(project_dir, sub, session_dir.name, include_all, configured or {},
                                      True, only_finished, include_unfinished)
    try:
        metrics_path(project_dir).parent.mkdir(parents=True, exist_ok=True)
        with file_lock(metrics_path(project_dir).parent / METRICS_LOCK_NAME):
            return _import_session_locked(project_dir, sub, session_dir.name, include_all, configured or {},
                                          dry_run, only_finished, include_unfinished)
    except LockTimeout as exc:
        raise MetricsError(str(exc)) from exc


def _import_session_locked(project_dir, sub, session, include_all, configured, dry_run, only_finished,
                           include_unfinished) -> list[dict]:
    events, _ = load_events(project_dir)
    known = {e.get("agent_id") for e in events if e.get("event") == "agent_invocation" and e.get("agent_id")}
    out = []
    for transcript in sorted(sub.glob("agent-*.jsonl")):
        agent_id = transcript.stem.removeprefix("agent-")
        if agent_id in known:
            continue
        meta_path = transcript.with_suffix(".meta.json")
        meta: dict = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
                meta = loaded if isinstance(loaded, dict) else {}
            except (OSError, json.JSONDecodeError):
                meta = {}
        agent_type = meta.get("agentType") if isinstance(meta.get("agentType"), str) else None
        finished = meta.get("finished")
        if only_finished and finished is not True:
            # Hâlâ çalışan (ör. arka plan) alt ajanın yarım transcript'i içe
            # alınırsa tekilleştirme yüzünden eksik sayılar kalıcılaşır.
            continue
        if finished is False and not include_unfinished:
            continue
        if not include_all and not (agent_type or "").startswith("nexus-"):
            continue
        try:
            entry = import_transcript(project_dir, transcript, agent_type=agent_type, agent_id=agent_id,
                                      session=session, configured=configured, dry_run=dry_run,
                                      partial=finished is not True)
        except OSError:
            continue  # okunamayan transcript: atla, uydurma
        if entry is not None:
            out.append(entry)
    return out


# --- özet -------------------------------------------------------------------

def task_durations(board) -> list[dict]:
    out = []
    for t in board.tasks.values():
        started = next((h["at"] for h in t.history if h["to"] == "running"), None)
        ended = next((h["at"] for h in reversed(t.history) if h["to"] in ("completed", "failed")), None)
        duration = None
        if started and ended and t.state in ("completed", "failed"):
            duration = (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds()
        out.append({"task": t.id, "state": t.state, "agent": t.agent, "started_at": started,
                    "ended_at": ended if t.state in ("completed", "failed") else None,
                    "duration_s": duration, "attempts": len(t.attempts)})
    return out


def summarize(events: list[dict], configured: dict[str, str]) -> dict:
    agents: dict[str, dict] = {}
    seen_ids: set[str] = set()
    for e in events:
        if e.get("event") not in ("agent_invocation", "agent_invocation_reported"):
            continue
        # Savunma: aynı alt ajan iki kez kaydedilmişse (eski sürüm) bir kez say.
        agent_id = e.get("agent_id")
        if isinstance(agent_id, str):
            if agent_id in seen_ids:
                continue
            seen_ids.add(agent_id)
        name = e.get("agent") or "unknown"
        a = agents.setdefault(name, {
            "invocations": 0, "from_transcript": 0, "reported_only": 0,
            "configured_model": configured.get(name.removeprefix("nexus-")),
            "runtime_models": [], "tokens": None, "duration_s": 0.0, "reported_duration_s": 0.0,
            # Model çağrısı sayısı: dökümdeki tekil asistan mesajları. Dökümü olmayan (yalnız
            # bildirilmiş) çağrılar için bilinmez → None kalır, sıfır yazılmaz.
            "model_calls": None,
        })
        a["invocations"] += 1
        if e.get("source") == TRANSCRIPT_SOURCE:
            a["from_transcript"] += 1
            for m in e.get("runtime_models") or []:
                if m not in a["runtime_models"]:
                    a["runtime_models"].append(m)
            if isinstance(e.get("tokens"), dict):
                a["tokens"] = a["tokens"] or {k: 0 for k in USAGE_KEYS}
                for k in USAGE_KEYS:
                    a["tokens"][k] += int(e["tokens"].get(k, 0))
            if isinstance(e.get("messages"), int) and not isinstance(e.get("messages"), bool):
                a["model_calls"] = (a["model_calls"] or 0) + e["messages"]
        else:
            a["reported_only"] += 1
        # Ölçülen (transcript) ve bildirilen süre ayrı tutulur; karıştırılmaz.
        if isinstance(e.get("duration_s"), (int, float)):
            key = "duration_s" if e.get("source") == TRANSCRIPT_SOURCE else "reported_duration_s"
            a[key] = round(a.get(key, 0.0) + e["duration_s"], 3)
    verifications = [e for e in events if e.get("event") == "verification"]
    measured = [a for a in agents.values() if a["tokens"]]
    totals = {
        "invocations": sum(a["invocations"] for a in agents.values()),
        "model_calls": sum(a["model_calls"] or 0 for a in agents.values()) if any(
            a["model_calls"] is not None for a in agents.values()) else None,
        "tokens": ({k: sum(a["tokens"][k] for a in measured) for k in USAGE_KEYS} if measured else None),
        "agent_duration_s": round(sum(a["duration_s"] for a in agents.values()), 3),
    }
    return {
        "agents": agents,
        "totals": totals,
        # Claude Code bu değerleri AgentNexus'a vermez: tahmin edilmez, "bilinmiyor" yazılır.
        "cost_usd": None,
        "remaining_quota": None,
        "unavailable": {"cost_usd": "not reported to AgentNexus by Claude Code",
                        "remaining_quota": "not exposed by Claude Code"},
        "verifications": {
            "runs": len(verifications),
            "passed": sum(1 for e in verifications if e.get("exit_code") == 0),
            "failed": sum(1 for e in verifications if e.get("exit_code") != 0),
        },
    }
