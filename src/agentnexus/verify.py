"""Doğrulama komutunu gerçekten koşturur ve kanıt kaydı üretir.

Kalite kapısı yalnız bu modülün ürettiği (`source: executed`) test kanıtını kabul
eder. Komut kabuk olmadan, liste olarak çalıştırılır; çıktının yalnız kısa bir
kuyruğu ve ayrıştırılmış başarısız test kimlikleri saklanır.
"""

from __future__ import annotations

import codecs
import io
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

TAIL_LINES = 20
TAIL_CHARS = 3000
MAX_FAILING = 50
MAX_FAILING_CHARS = 512
MAX_LINE_CHARS = 16384
READ_BYTES = 8192
MAX_OUTPUT_BYTES = 128 * 1024 * 1024  # stdout + stderr; aşılırsa başarılı kanıt üretilmez

# Yaygın test çalıştırıcılarının başarısızlık satırları.
_FAIL_PATTERNS = (
    re.compile(r"^(?:FAILED|ERROR)\s+(\S+)"),          # pytest -ra / özet
    re.compile(r"^--- FAIL:\s+(\S+)"),                  # go test
    re.compile(r"^\s*(?:✕|×)\s+(.+?)\s*(?:\(\d+\s*ms\))?$"),  # jest / vitest
    re.compile(r"^test\s+(\S+)\s+\.\.\.\s+FAILED$"),   # cargo test
    re.compile(r"^(?:FAIL|ERROR):\s+(\S+\s+\([^)]+\))"),  # unittest
)


# Kanıtta saklanan çıktı kuyruğunda yaygın gizli bilgi kalıpları maskelenir.
# Bu bir güvence değil, en iyi çaba filtresidir (bkz. SECURITY.md).
_SECRET_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     "[REDACTED PRIVATE KEY]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
                r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|"
                r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})"), "[REDACTED]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b([A-Za-z0-9_.-]*(?:api[_-]?key|secret|token|passwd|password|credential|"
                r"authorization)[A-Za-z0-9_.-]*)(\s*[=:]\s*)(\"[^\"\n]*\"|'[^'\n]*'|\S+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+):[^\s@/]+@"), r"\1:[REDACTED]@"),
)


def redact(text: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _kill_tree(proc: subprocess.Popen) -> None:
    """Zaman aşımına uğrayan komutu ve alt süreçlerini sonlandırır."""
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows'ta CI kapsar
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=10)  # boruları okuyucu thread'ler boşaltır; çıktı burada biriktirilmez
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


class VerifyError(RuntimeError):
    """Komut hiç çalıştırılamadı (bulunamadı, zaman aşımı...)."""


def parse_failures(output: str) -> list[str]:
    found: list[str] = []
    for line in output.splitlines():
        for pattern in _FAIL_PATTERNS:
            m = pattern.match(line.rstrip())
            if m:
                name = redact(m.group(1).strip())
                if name and name not in found:
                    found.append(name)
                break
        if len(found) >= MAX_FAILING:
            break
    return found


def _tail(text: str) -> str:
    lines = text.rstrip().splitlines()[-TAIL_LINES:]
    out = "\n".join(lines)
    return out[-TAIL_CHARS:]


class _PemFilter:
    """Parçalar/satırlar arasına bölünmüş PEM anahtarını gövdesini tutmadan eler."""

    def __init__(self):
        self.pending = ""
        self.state = "text"

    def feed(self, text: str, final: bool = False) -> str:
        data, self.pending = self.pending + text, ""
        out = []
        while data:
            if self.state in ("text", "private"):
                marker = "-----BEGIN " if self.state == "text" else "-----END "
                index = data.find(marker)
                if index < 0:
                    keep = 0 if final else min(len(data), len(marker) - 1)
                    if self.state == "text":
                        out.append(data[:-keep] if keep else data)
                    self.pending = data[-keep:] if keep else ""
                    break
                if self.state == "text":
                    out.append(data[:index])
                data = data[index + len(marker):]
                self.state = "begin" if self.state == "text" else "end"
            else:
                end, newline = data.find("-----"), data.find("\n")
                if newline >= 0 and (end < 0 or newline < end):
                    if self.state == "begin":
                        out.append("-----BEGIN " + data[:newline + 1])
                    self.state = "text" if self.state == "begin" else "private"
                    data = data[newline + 1:]
                elif end >= 0:
                    private = re.fullmatch(r"[A-Z ]*PRIVATE KEY", data[:end]) is not None
                    if self.state == "begin":
                        out.append("[REDACTED PRIVATE KEY]" if private else "-----BEGIN " + data[:end + 5])
                        self.state = "private" if private else "text"
                    else:
                        self.state = "text" if private else "private"
                    data = data[end + 5:]
                elif len(data) > MAX_LINE_CHARS:
                    # Bozuk, sınırsız başlık gövdeyi sızdırmamalı; geçerli kapanışa kadar ele.
                    if self.state == "begin":
                        out.append("[REDACTED OVERSIZED PEM HEADER]")
                    self.state = "private"
                    break
                elif final:
                    if self.state == "begin":
                        out.append("-----BEGIN " + data)
                    break
                else:
                    self.pending = data
                    break
        return "".join(out)


_CREDENTIAL_NAME = (r"[A-Za-z0-9_.-]*(?:api[_-]?key|secret|token|passwd|password|credential|"
                    r"authorization)[A-Za-z0-9_.-]*")
_VALUE_PENDING = re.compile(rf"(?i)\b{_CREDENTIAL_NAME}\s*[=:]\s*$|\bbearer\s*$")
_NAME_PENDING = re.compile(rf"(?i)\b{_CREDENTIAL_NAME}\s*$")
_FIRST_VALUE = re.compile(r'''^\s*(?:"[^"\n]*"|'[^'\n]*'|\S+)''')


class _OutputCapture:
    """Tek akış: sınırlı satır, maskelenmiş kuyruk ve sınırlı başarısız test kimlikleri."""

    def __init__(self):
        self.pem = _PemFilter()
        self.line = ""
        self.line_end = ""
        self.oversized = False
        self.limited = False
        self.pending_secret = None
        self.leading_separator = None
        self.blank_lines = 0
        self.lines: deque[str] = deque(maxlen=TAIL_LINES)
        self.failing: list[str] = []
        self.cached_key = self.cached_line = None

    def feed(self, text: str, final: bool = False) -> None:
        parts = self.pem.feed(text, final).split("\n")
        self._append_part(parts[0])
        if len(parts) > 1:
            self._finish_line()
            # Yalnız tam ve bitişik eş satırları grupla. Boru okuma boyutu sabittir.
            for part, run in groupby(parts[1:-1]):
                self._append_part(part)
                self._finish_line(len(list(run)))
            self._append_part(parts[-1])
        if final and (self.line or self.oversized):
            self._finish_line()

    def _append_part(self, part: str) -> None:
        self.line_end = (self.line_end + part)[-1024:]
        if not self.oversized:
            if len(self.line) + len(part) <= MAX_LINE_CHARS:
                self.line += part
            else:
                self.line = ""
                self.oversized = self.limited = True

    def _redact_line(self, raw: str) -> tuple[str, str | None, list[str]]:
        key = (raw, self.pending_secret, self.oversized)
        if key == self.cached_key:
            return self.cached_line
        previous = self.pending_secret
        pending = ("value" if _VALUE_PENDING.search(raw) else
                   "separator" if _NAME_PENDING.search(raw) else None)
        if self.oversized:
            safe = f"[output line omitted: exceeds {MAX_LINE_CHARS} characters]"
        else:
            safe = redact(raw)
            if previous == "separator":
                separator = re.match(r"^\s*[=:]\s*", safe)
                if separator:
                    safe = safe[separator.end():]
                    previous = "value"
            if previous == "value":
                value = _FIRST_VALUE.match(safe)
                if value:
                    safe = "[REDACTED]" + safe[value.end():]
                elif not safe.strip():
                    pending = "value"
            elif previous == "separator" and not raw.strip():
                pending = "separator"
        self.cached_key = key
        self.cached_line = (safe, pending, [] if self.oversized else parse_failures(safe))
        return self.cached_line

    def _finish_line(self, repetitions: int = 1) -> None:
        raw = self.line_end if self.oversized else self.line
        if self.leading_separator is None and raw.strip():
            self.leading_separator = re.match(r"^\s*[=:]", raw) is not None
        while repetitions:
            safe, self.pending_secret, names = self._redact_line(raw)
            for name in names:
                if len(name) > MAX_FAILING_CHARS or len(self.failing) >= MAX_FAILING:
                    self.limited = True
                elif name not in self.failing:
                    self.failing.append(name)
            if safe.strip():
                self.lines.extend([""] * min(self.blank_lines, TAIL_LINES))
                self.lines.append(safe[-TAIL_CHARS:])
                self.blank_lines = 0
            else:
                self.blank_lines = min(self.blank_lines + 1, TAIL_LINES)
            repetitions -= 1
            # Gizli değer bağlamı da aynı kaldıysa kalan tekrarlar yeni bilgi taşımaz.
            if repetitions and self.cached_key == (raw, self.pending_secret, self.oversized):
                if names and len(self.failing) >= MAX_FAILING:
                    self.limited = True
                if safe.strip():
                    self.lines.extend([safe[-TAIL_CHARS:]] * min(repetitions, TAIL_LINES))
                else:
                    self.blank_lines = min(self.blank_lines + repetitions, TAIL_LINES)
                break
        self.line = self.line_end = ""
        self.oversized = False

    def tail(self) -> str:
        return _tail("\n".join(self.lines))


def run_verification(command: list[str], cwd: Path, timeout: float) -> dict:
    """Komutu çalıştırır; kanıt sözlüğü döndürür (kimlik/zaman damgası hariç)."""
    if not command:
        raise VerifyError("no verification command given (use: task verify ID -- <command>)")
    first = command[0]
    if "/" in first or "\\" in first:
        # Göreli yol proje dizinine göre çözülür (sürecin cwd'sine göre değil).
        candidate = Path(first) if Path(first).is_absolute() else Path(cwd) / first
        exe = str(candidate) if candidate.is_file() else None
    else:
        # Tam yol: Windows'ta npm.CMD gibi uzantılı dosyalar ancak böyle çalışır.
        exe = shutil.which(first)
    if exe is None:
        raise VerifyError(f"command not found: {first!r}")
    started_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    started = time.monotonic()
    # Komut kendi süreç grubunda başlatılır: zaman aşımında yalnız doğrudan alt
    # süreç değil, onun başlattığı test çalışanları da sonlandırılır.
    group: dict = ({"start_new_session": True} if os.name == "posix"
                   else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)})
    try:
        proc = subprocess.Popen(
            [exe, *command[1:]],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **group,
        )
    except OSError as exc:
        raise VerifyError(f"could not run {command[0]!r}: {exc}") from exc
    captures = [_OutputCapture(), _OutputCapture()]
    wake = threading.Event()
    budget_lock = threading.Lock()
    total_bytes = 0
    exceeded = False
    errors: list[Exception] = []

    def drain(pipe, capture):
        nonlocal total_bytes, exceeded
        decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), True)
        try:
            with pipe:
                while chunk := pipe.read1(READ_BYTES):
                    with budget_lock:
                        total_bytes += len(chunk)
                        exceeded = total_bytes > MAX_OUTPUT_BYTES
                    if exceeded:
                        # Ana thread ağacı sonlandırana kadar boruyu kapatma:
                        # üst süreç BrokenPipe ile erken ölürse Windows taskkill
                        # çocuklarını artık onun PID'sinden bulamayabilir.
                        wake.set()
                        continue
                    capture.feed(decoder.decode(chunk))
                if not exceeded:
                    capture.feed(decoder.decode(b"", final=True), final=True)
        except Exception as exc:
            errors.append(exc)
        finally:
            wake.set()

    readers = [threading.Thread(target=drain, args=(pipe, capture), daemon=True)
               for pipe, capture in zip((proc.stdout, proc.stderr), captures)]
    try:
        for reader in readers:
            reader.start()
        deadline = started + timeout
        while True:
            if exceeded:
                raise VerifyError(f"verification output exceeded the {MAX_OUTPUT_BYTES}-byte output limit "
                                  "(process tree terminated)")
            if errors:
                raise VerifyError("could not read verification output (process tree terminated)") from errors[0]
            if proc.poll() is not None and not any(reader.is_alive() for reader in readers):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VerifyError(f"verification timed out after {timeout:g}s (process tree terminated)")
            wake.wait(min(remaining, .05))
            wake.clear()
    except BaseException:
        _kill_tree(proc)  # Ctrl-C vb.: yetim test süreçleri bırakma
        raise
    finally:
        for reader, pipe in zip(readers, (proc.stdout, proc.stderr)):
            if reader.ident is not None:
                reader.join(timeout=2)
            else:
                pipe.close()
    duration = round(time.monotonic() - started, 3)
    # Eski stdout-sonra-stderr sırası korunur; her iki akış zaten maskeli ve sınırlıdır.
    stdout, stderr = captures
    cross_stream_secret = (stdout.pem.state in ("private", "end") or stdout.pending_secret == "value"
                           or (stdout.pending_secret == "separator" and stderr.leading_separator))
    if cross_stream_secret:
        # Eski birleştirme stdout+stderr idi. stdout'taki eksik bir anahtar/değer
        # stderr'e taşmış olabilir; gövdenin başı artık tamponda olmayabilir.
        # İkinci akışın kanıtını kısmen açık bırakmak yerine tamamını ele.
        stderr = _OutputCapture()
        stderr.feed("[stderr omitted: secret continued from stdout]", final=True)
        stdout.limited = True
    failing = list(dict.fromkeys(stdout.failing + stderr.failing))
    if len(failing) > MAX_FAILING:
        stdout.limited = True
        failing = failing[:MAX_FAILING]
    stdout_text, stderr_text = stdout.tail(), stderr.tail()
    output = stdout_text + ("\n" + stderr_text if stderr_text else "")
    return {
        "source": "executed",
        "command": list(command),
        "started_at": started_at,
        "exit_code": proc.returncode,
        "duration_s": duration,
        "failing": failing,
        "tail": redact(_tail(output)),
        "output_bytes": total_bytes,
        "output_limited": any(capture.limited for capture in captures),
    }
