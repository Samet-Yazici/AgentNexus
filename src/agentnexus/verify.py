"""Doğrulama komutunu gerçekten koşturur ve kanıt kaydı üretir.

Kalite kapısı yalnız bu modülün ürettiği (`source: executed`) test kanıtını kabul
eder. Komut kabuk olmadan, liste olarak çalıştırılır; çıktının yalnız kısa bir
kuyruğu ve ayrıştırılmış başarısız test kimlikleri saklanır.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

TAIL_LINES = 20
TAIL_CHARS = 3000
MAX_FAILING = 50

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
        proc.communicate(timeout=10)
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
                name = m.group(1).strip()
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
            text=True,
            encoding="utf-8",   # yerel kod sayfası değil: test çıktısı çoğunlukla UTF-8'dir
            errors="replace",
            **group,
        )
    except OSError as exc:
        raise VerifyError(f"could not run {command[0]!r}: {exc}") from exc
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(proc)
        raise VerifyError(f"verification timed out after {timeout:g}s (process tree terminated)") from exc
    except BaseException:
        _kill_tree(proc)  # Ctrl-C vb.: yetim test süreçleri bırakma
        raise
    duration = round(time.monotonic() - started, 3)
    output = (stdout or "") + ("\n" + stderr if stderr else "")
    return {
        "source": "executed",
        "command": list(command),
        "started_at": started_at,
        "exit_code": proc.returncode,
        "duration_s": duration,
        "failing": parse_failures(output),
        "tail": redact(_tail(output)),
    }
