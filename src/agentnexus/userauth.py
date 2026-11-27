"""Kullanıcı onayı için bilgi faktörü: onay parolası.

`agentnexus task approve` varsayılan olarak yalnız "bir terminalde, Claude
Code'un dışında çalışıyor" olduğunu denetler. Bu bir KİMLİK DOĞRULAMA değildir:
süreç ağacından kopup sözde-terminal süren bir süreç onu taklit edebilir.

Onay parolası bunun yerine bir bilgi faktörü koyar: parola hiçbir yerde düz
metin tutulmaz (PBKDF2-HMAC-SHA256, tuzlu), yalnız kullanıcının terminalinden
`getpass` ile okunur; ajan parolayı bilmediği için sözde-terminal açsa da onay
veremez.

Güven sınırı — dürüstçe:
* Özet dosyası (`~/.agentnexus/approval.json`) kullanıcının ev dizinindedir.
  Kısıtsız kabuğu olan bir süreç bu dosyanın ÜZERİNE YAZARAK kendi parolasını
  koyabilir. Bunu engelleyen şey AgentNexus değil, Claude Code'un sandbox'ıdır
  (yazmayı çalışma dizinine sınırlar). Sandbox kapalıyken parola, sahte onayı
  zorlaştırır ama imkânsız kılmaz.
* `.agentnexus/tasks.json` dosyasını doğrudan düzenleyebilen bir süreç onay
  mekanizmasının tamamını atlar. Bu belge o sınırı değiştirmez.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from agentnexus.fsutil import atomic_write_text

ITERATIONS = 600_000
MIN_LENGTH = 8


def user_dir() -> Path:
    override = os.environ.get("AGENTNEXUS_USER_DIR")
    return Path(override).expanduser() if override else Path.home() / ".agentnexus"


def _path() -> Path:
    return user_dir() / "approval.json"


def _digest(passphrase: str, salt: bytes, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations).hex()


def is_configured() -> bool:
    return _path().is_file()


def set_passphrase(passphrase: str) -> Path:
    if len(passphrase) < MIN_LENGTH:
        raise ValueError(f"the approval passphrase must have at least {MIN_LENGTH} characters")
    salt = secrets.token_bytes(16)
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    atomic_write_text(path, json.dumps({"scheme": "pbkdf2-sha256", "iterations": ITERATIONS, "salt": salt.hex(),
                                        "hash": _digest(passphrase, salt, ITERATIONS)}) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def verify(passphrase: str) -> bool:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        salt = bytes.fromhex(data["salt"])
        iterations = int(data["iterations"])
        expected = str(data["hash"])
        if data.get("scheme") != "pbkdf2-sha256" or not 1000 <= iterations <= 10_000_000:
            return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return hmac.compare_digest(_digest(passphrase, salt, iterations), expected)


def clear() -> None:
    try:
        _path().unlink()
    except FileNotFoundError:
        pass
