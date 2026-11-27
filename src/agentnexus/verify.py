"""Doğrulama komutunu gerçekten koşturur ve kanıt kaydı üretir.

Kalite kapısı yalnız bu modülün ürettiği (`source: executed`) test kanıtını kabul
eder. Komut kabuk olmadan, liste olarak çalıştırılır; çıktının yalnız kısa bir
kuyruğu ve ayrıştırılmış başarısız test kimlikleri saklanır.
"""

from __future__ import annotations

import re
import shutil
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
    try:
        proc = subprocess.run(
            [exe, *command[1:]],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VerifyError(f"verification timed out after {timeout:g}s") from exc
    except OSError as exc:
        raise VerifyError(f"could not run {command[0]!r}: {exc}") from exc
    duration = round(time.monotonic() - started, 3)
    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    return {
        "source": "executed",
        "command": list(command),
        "started_at": started_at,
        "exit_code": proc.returncode,
        "duration_s": duration,
        "failing": parse_failures(output),
        "tail": _tail(output),
    }
