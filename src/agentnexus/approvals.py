"""Onay doğrulama: bir orkestratör onayını GERÇEKTEN hangi model verdi?

Yapılandırılmış model (ajan dosyasındaki `model:`) ile çalışan model aynı
olmayabilir (yedek zinciri, erişilemezlik, başka bir ajanın kendini orkestratör
olarak tanıtması). Alt ajanın Bash ortamında ajan kimliği ya da model yoktur
(2.1.332'de canlı doğrulandı), bu yüzden doğrulama Claude Code'un kendi oturum
transcript'inden yapılır:

1. Onay kaydedilirken oturum kimliği (`CLAUDE_CODE_SESSION_ID`) saklanır.
2. O oturumun transcript'lerinde, `agentnexus task review <ID> --reviewer
   orchestrator --verdict <karar>` komutunu içeren araç çağrısı aranır.
3. O çağrıyı yapan asistan mesajının `model` alanı = doğrulanmış çalışma modeli;
   transcript'in ajan türü (`agent-*.meta.json` → `agentType`) = onayı veren kimlik.

Bulunamazsa onay "doğrulanmamış" kalır ve doğrulanmış onay isteyen kapıyı
geçemez. Hiçbir şey tahmin edilmez.

Sınır: transcript biçimi Claude Code'un belgelenmiş kararlı bir arayüzü değildir
ve kullanıcının dosya izinleriyle çalışan, kısıtsız kabuğu olan bir süreç bu
dosyaları taklit edebilir. Bu doğrulama sessiz/yanlışlıkla sahte onayı önler;
düşmanca bir yerel sürece karşı kriptografik güvence değildir.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCE = "claude-code-transcript"
MAIN_SESSION = "main-session"
ORCHESTRATOR_AGENT = "nexus-orchestrator"
_SESSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_REVIEW_CMD = re.compile(r"\bagentnexus(?:\.exe)?\b[^\n]*?\btask\s+review\b")
_SPLIT = re.compile(r"&&|\|\||;|\n")
_SHELL_TOOLS = ("Bash", "PowerShell")
WINDOW = timedelta(minutes=15)
SKEW = timedelta(seconds=30)


def _parse_time(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _inside(path: str, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _matches(command: str, task_id: str, verdict: str) -> bool:
    for piece in _SPLIT.split(command):
        if not _REVIEW_CMD.search(piece):
            continue
        if not re.search(rf"(?<![\w-]){re.escape(task_id)}(?![\w-])", piece):
            continue
        if not re.search(r"--reviewer[=\s]+['\"]?(?:nexus-)?orchestrator\b", piece):
            continue
        if not re.search(rf"--verdict[=\s]+['\"]?{re.escape(verdict)}(?![\w-])", piece):
            continue
        return True
    return False


def _transcripts(session: str, projects_dir: Path) -> list[tuple[Path, str]]:
    """(transcript yolu, ajan türü) çiftleri: ana oturum + tüm alt ajanlar."""
    out: list[tuple[Path, str]] = []
    if not _SESSION_RE.match(session) or not projects_dir.is_dir():
        return out
    for main in projects_dir.glob(f"*/{session}.jsonl"):
        out.append((main, MAIN_SESSION))
    for sub in projects_dir.glob(f"*/{session}/subagents"):
        for transcript in sorted(sub.glob("agent-*.jsonl")):
            agent_type = "unknown"
            meta = transcript.with_suffix(".meta.json")
            if meta.is_file():
                try:
                    loaded = json.loads(meta.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("agentType"), str):
                        agent_type = loaded["agentType"]
                except (OSError, json.JSONDecodeError):
                    pass
            out.append((transcript, agent_type))
    return out


def find_issuer(session: str, projects_dir: Path, project_root: Path, task_id: str, verdict: str,
                recorded_at: str) -> dict | None:
    """Onay komutunu veren asistan mesajını bulur; yoksa None."""
    recorded = _parse_time(recorded_at)
    if recorded is None:
        return None
    best: dict | None = None
    for path, agent_type in _transcripts(session, projects_dir):
        try:
            handle = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if "review" not in line or "agentnexus" not in line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict) or item.get("type") != "assistant":
                    continue
                msg = item.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
                    continue
                cwd = item.get("cwd")
                if not isinstance(cwd, str) or not _inside(cwd, project_root):
                    continue  # başka projede verilmiş komut bu projenin onayı sayılmaz
                stamp = _parse_time(item.get("timestamp") or "")
                if stamp is None or stamp > recorded + SKEW or stamp < recorded - WINDOW:
                    continue
                model = msg.get("model")
                if not isinstance(model, str) or not model or model.startswith("<"):
                    continue
                for block in msg["content"]:
                    if not (isinstance(block, dict) and block.get("type") == "tool_use"
                            and block.get("name") in _SHELL_TOOLS):
                        continue
                    command = (block.get("input") or {}).get("command")
                    if isinstance(command, str) and _matches(command, task_id, verdict):
                        if best is None or stamp > best["_stamp"]:
                            best = {"_stamp": stamp, "model": model, "agent_type": agent_type,
                                    "transcript": path.name}
    if best is None:
        return None
    best.pop("_stamp")
    return best


def verify_task_approvals(task, project_root: Path, projects_dir: Path, now: datetime) -> int:
    """Görevin doğrulanmamış orkestratör onaylarını transcript'ten doğrular.

    Kanıt sözlüklerini yerinde günceller; doğrulanan onay sayısını döndürür.
    """
    verified = 0
    for ev in task.evidence:
        if ev.get("kind") != "review" or ev.get("reviewer") != "orchestrator":
            continue
        if ev.get("verified_runtime_model") or not ev.get("session"):
            continue
        found = find_issuer(ev["session"], projects_dir, project_root, task.id, ev.get("verdict", ""), ev["at"])
        if found is None:
            continue
        ev["verified_runtime_model"] = found["model"]
        ev["issuer_agent_type"] = found["agent_type"]
        ev["verification_source"] = SOURCE
        ev["verified_at"] = now.astimezone(timezone.utc).isoformat(timespec="microseconds")
        verified += 1
    return verified
