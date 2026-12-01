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
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCE = "claude-code-transcript"
REVIEW_SOURCE = "claude-code-review-transcript"
REVIEW_MARKER = "AGENTNEXUS_REVIEW "
MAIN_SESSION = "main-session"
ORCHESTRATOR_AGENT = "nexus-orchestrator"
_SESSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_SHELL_TOOLS = ("Bash", "PowerShell")
_VALUE_OPTIONS = frozenset({"--reviewer", "--verdict", "--summary", "--project-dir", "--session"})
WINDOW = timedelta(minutes=15)   # izin istemi beklerken komut ile kayıt arasında geçebilecek süre
SKEW = timedelta(seconds=5)      # komut her zaman kayıttan ÖNCE verilir; yalnız saat yuvarlaması payı


def _parse_time(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _inside(path: str, root: Path) -> bool:
    from agentnexus.detect import belongs_to_project
    return belongs_to_project(Path(path), root)


def _command_context(words: list[str], cwd: str, root: Path, session: str) -> bool:
    """Açık CLI hedefi/session, transcript'in doğruladığı bağlamı değiştiremez."""
    from agentnexus.state import canonical_root
    for i, arg in enumerate(words):
        name, eq, value = arg.partition("=")
        if name not in ("--project-dir", "--session"):
            continue
        value = value if eq else (words[i + 1] if i + 1 < len(words) else "")
        if name == "--session" and value != session:
            return False
        if name == "--project-dir":
            if not value or any(c in value for c in "$`~"):
                return False
            target = Path(value) if Path(value).is_absolute() else Path(cwd) / value
            if canonical_root(target) != canonical_root(root):
                return False
    return True


def _segment_cwd(segments: list[list[str]], index: int, cwd: str, root: Path) -> str | None:
    current = Path(cwd)
    for words in segments[:index]:
        if words[0] == "cd":
            if len(words) != 2 or any(c in words[1] for c in "$`~"):
                return None
            current = (current / words[1]).resolve()
            if not _inside(str(current), root):
                return None
    return str(current)


def _segments(command: str) -> list[list[str]]:
    """Komutu tırnaklara saygılı biçimde, denetim operatörlerinden bölerek sözcüklere ayırır."""
    lexer = shlex.shlex(command.replace("\r", "").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return []
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok and all(c in "();<>|&" for c in tok):
            segments.append([])
        else:
            segments[-1].append(tok)
    return [seg for seg in segments if seg]


def parse_review_command(words: list[str]) -> dict | None:
    """`agentnexus task review <ID> --reviewer R --verdict V …` çağrısını ayrıştırır.

    Komut `agentnexus` ile BAŞLAMALIDIR (`echo agentnexus task review …` onay değildir);
    görev kimliği konumsal argümandır (özet metninde geçen bir kimlik sayılmaz).
    """
    if len(words) < 4 or Path(words[0]).name not in ("agentnexus", "agentnexus.exe"):
        return None
    if words[1:3] != ["task", "review"]:
        return None
    options: dict[str, str] = {}
    positional: list[str] = []
    rest = words[3:]
    i = 0
    while i < len(rest):
        word = rest[i]
        name, eq, value = word.partition("=")
        if name in _VALUE_OPTIONS:
            if eq:
                options[name] = value
            elif i + 1 < len(rest):
                options[name] = rest[i + 1]
                i += 1
        elif not word.startswith("-"):
            positional.append(word)
        i += 1
    if len(positional) != 1 or "--reviewer" not in options or "--verdict" not in options:
        return None
    return {"task_id": positional[0], "reviewer": options["--reviewer"].removeprefix("nexus-"),
            "verdict": options["--verdict"]}


def _matching_segments(command: str, task_id: str, verdict: str, reviewer: str = "orchestrator") -> list[int]:
    """Komut içinde, birebir bu görev/kimlik/karar için olan `task review` çağrılarının sıra numaraları.

    Bir araç çağrısı birden çok komutu zincirleyebilir (`…review A ; …review B`); her biri
    AYRI bir çağrıdır ve ayrı bir kaydı doğrular.
    """
    wanted = {"task_id": task_id, "reviewer": reviewer, "verdict": verdict}
    return [i for i, words in enumerate(_segments(command)) if parse_review_command(words) == wanted]


def _matches(command: str, task_id: str, verdict: str, reviewer: str = "orchestrator") -> bool:
    return bool(_matching_segments(command, task_id, verdict, reviewer))


def legacy_marker(call_id: str, reviewer: str, verdict: str) -> str:
    """v0.3.0 öncesi kayıtlar araç çağrısının TAMAMINI tek kimlikle tüketirdi (`dosya:kimlik`).
    Öyle bir kaydın tükettiği şey, o çağrıdaki kendi kimlik/karar komutudur."""
    return f"{call_id}|{reviewer}|{verdict}"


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
                recorded_at: str, reviewer: str = "orchestrator",
                consumed: frozenset[str] | set[str] = frozenset()) -> dict | None:
    """Kaydı üreten araç çağrısını bulur; yoksa None.

    Aday: bu projede (`cwd`), kayıttan en fazla `WINDOW` önce verilmiş, kayıttan
    SONRA verilmemiş, başka bir kayıt tarafından TÜKETİLMEMİŞ ve birebir bu
    görev/kimlik/karar için olan `agentnexus task review` çağrısı. Birden çok
    aday varsa kayda en yakın (en geç) olan seçilir.

    Bağlama birimi araç çağrısının içindeki TEK komuttur (`dosya:çağrı#sıra`): zincirlenmiş
    bir Bash çağrısındaki her `task review` komutu yalnız bir kaydı doğrulayabilir. Böylece
    aynı çağrıda verilen inceleyici, güvenlik ve orkestratör kararları ayrı ayrı doğrulanır;
    bir kez verilmiş gerçek bir onay ise sonradan yazılan başka bir kayda "tekrar oynatılamaz".
    """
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
            for number, line in enumerate(handle):
                if "review" not in line or "agentnexus" not in line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict) or item.get("type") != "assistant" or item.get("sessionId") != session:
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
                for index, block in enumerate(msg["content"]):
                    if not (isinstance(block, dict) and block.get("type") == "tool_use"
                            and block.get("name") in _SHELL_TOOLS):
                        continue
                    command = (block.get("input") or {}).get("command")
                    if not isinstance(command, str):
                        continue
                    raw_id = block.get("id") if isinstance(block.get("id"), str) else f"{number}:{index}"
                    call_id = f"{path.name}:{raw_id}"  # transcript'e özgü: kimlik çakışması tüketimi bozmasın
                    if legacy_marker(call_id, reviewer, verdict) in consumed:
                        continue  # eski biçimli bir kayıt bu çağrıdaki aynı kimlik/karar komutunu tüketmiş
                    for segment in _matching_segments(command, task_id, verdict, reviewer):
                        segments = _segments(command)
                        actual_cwd = _segment_cwd(segments, segment, cwd, project_root)
                        if actual_cwd is None or not _command_context(segments[segment], actual_cwd, project_root, session):
                            continue
                        key = f"{call_id}#{segment}"
                        if key in consumed:
                            continue
                        if best is None or stamp > best["_stamp"]:
                            best = {"_stamp": stamp, "model": model, "agent_type": agent_type,
                                    "transcript": path.name, "tool_use_id": key}
                        break  # bu çağrıdaki ilk tüketilmemiş eşleşen komut
    if best is None:
        return None
    best.pop("_stamp")
    return best


def review_binding(task, evidence: dict, project_root: Path) -> dict:
    from agentnexus.state import project_id
    return {"project_id": project_id(project_root), "task_id": task.id, "epoch": evidence["epoch"],
            "fingerprint": evidence.get("fingerprint"), "verdict": evidence["verdict"]}


def find_review_report(task, evidence: dict, project_root: Path, projects_dir: Path,
                       consumed: set[str]) -> dict | None:
    """Salt-okunur ajanın son yanıtını doğrular; aktaranın Bash çağrısı karar değildir."""
    session = evidence.get("session")
    recorded = _parse_time(evidence.get("at", ""))
    if not session or recorded is None or not evidence.get("fingerprint"):
        return None
    expected = review_binding(task, evidence, project_root)
    role = "nexus-" + evidence["reviewer"]
    best = None
    for path, agent_type in _transcripts(session, projects_dir):
        if agent_type != role:
            continue
        final = None
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle):
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict) and item.get("type") == "assistant":
                        final = (number, item)
        except OSError:
            continue
        if final is None:
            continue
        number, item = final
        msg = item.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            continue
        model = msg.get("model")
        if not isinstance(model, str) or not model or model.startswith("<"):
            continue
        cwd = item.get("cwd")
        stamp = _parse_time(item.get("timestamp") or "")
        if (item.get("sessionId") != session or not isinstance(cwd, str) or not _inside(cwd, project_root)
                or stamp is None or not recorded - WINDOW <= stamp <= recorded + SKEW):
            continue
        blocks = msg["content"]
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks):
            continue  # ara araç çağrısı nihai karar değildir
        text = "\n".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
                         and isinstance(b.get("text"), str)).strip()
        if (not text.startswith("VERDICT: " + evidence["verdict"] + "\n")
                or sum(line.startswith("VERDICT:") for line in text.splitlines()) != 1):
            continue
        markers = [line[len(REVIEW_MARKER):] for line in text.splitlines() if line.startswith(REVIEW_MARKER)]
        if len(markers) != 1:
            continue
        try:
            binding = json.loads(markers[0])
        except json.JSONDecodeError:
            continue
        if binding != expected or type(binding.get("epoch")) is not int:
            continue
        report_id = f"{path.name}:{msg.get('id') or number}"
        if report_id in consumed:
            continue
        if best is None or stamp > best["stamp"]:
            best = {"stamp": stamp, "report_id": report_id, "agent_type": agent_type,
                    "binding": binding}
    if best:
        best.pop("stamp")
    return best


def verify_task_approvals(task, project_root: Path, projects_dir: Path, now: datetime) -> int:
    """Görevin inceleme/onay kayıtlarını üreten araç çağrılarını transcript'ten bulur.

    * Orkestratör onayı: `verified_runtime_model` + `issuer_agent_type` doldurulur.
    * Reviewer/security: kaydı aktaranın `issuer_agent_type` alanı ayrıdır;
      bağımsız karar, salt-okunur ajanın son yanıtından `verified_review`,
      `review_agent_type`, `review_session` ve `review_report_id` ile doğrulanır.
      Yalnız aktarma komutu bulunması bağımsız karar kanıtı değildir.

    Kayıtlar zaman sırasıyla işlenir; her araç çağrısı tek kayda bağlanır.
    Kanıt sözlüklerini yerinde günceller; bu çağrıda yeni karar/komut kanıtı
    bulunan kayıt sayısını döndürür (aynı kayıt çağrı başına bir kez sayılır).
    """
    reviews = [e for e in task.evidence if e.get("kind") == "review"]
    consumed = {e["issuer_tool_use_id"] for e in reviews if e.get("issuer_tool_use_id")}
    for e in reviews:
        used = e.get("issuer_tool_use_id")
        if used and "#" not in used:
            consumed.add(legacy_marker(used, e.get("reviewer", ""), e.get("verdict", "")))
    verified = 0
    consumed_reports = {e["review_report_id"] for e in reviews if e.get("review_report_id")}
    for ev in reviews:
        if not ev.get("session") or ev.get("reviewer") == "user":
            continue
        report_verified = False
        if ev.get("reviewer") in ("reviewer", "security") and not ev.get("review_report_id"):
            report = find_review_report(task, ev, project_root, projects_dir, consumed_reports)
            if report:
                consumed_reports.add(report["report_id"])
                ev.update(review_report_id=report["report_id"], review_agent_type=report["agent_type"],
                          verified_review=report["binding"], verification_source=REVIEW_SOURCE,
                          review_session=ev["session"],
                          verified_at=now.astimezone(timezone.utc).isoformat(timespec="microseconds"))
                verified += 1
                report_verified = True
        if ev.get("issuer_tool_use_id"):
            continue
        found = find_issuer(ev["session"], projects_dir, project_root, task.id, ev.get("verdict", ""), ev["at"],
                            reviewer=ev.get("reviewer", ""), consumed=consumed)
        if found is None:
            continue
        consumed.add(found["tool_use_id"])
        ev["issuer_tool_use_id"] = found["tool_use_id"]
        ev["issuer_agent_type"] = found["agent_type"]
        if ev.get("reviewer") == "orchestrator":
            ev["verified_runtime_model"] = found["model"]
            ev["verification_source"] = SOURCE
            ev["verified_at"] = now.astimezone(timezone.utc).isoformat(timespec="microseconds")
        if not report_verified:
            verified += 1
    return verified
