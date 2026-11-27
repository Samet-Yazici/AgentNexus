"""Çalışma zamanı ayarları: kalite kapıları, kendini onarma ve kurtarma.

`.agentnexus/config.json` içindeki isteğe bağlı bölümlerden okunur. Bölüm yoksa
varsayılanlar geçerlidir. Bilinmeyen anahtar ya da yanlış tür hata verir; sessizce
yok sayılmaz, çünkü yanlış yazılmış bir kapı ayarı kapıyı fark edilmeden kapatabilir.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from agentnexus.memory import CONFIG_FILENAME, ConfigError, memory_root

PRIORITIES: tuple[str, ...] = ("low", "normal", "high", "critical")
SEVERITIES: tuple[str, ...] = ("info", "low", "medium", "high", "critical")

DEFAULTS: dict = {
    "quality_gates": {
        # Kod değiştiren görevlerde AgentNexus'un koştuğu geçen bir test zorunlu.
        "require_tests": True,
        # Bu önceliklerdeki görevler bağımsız inceleme ister.
        "review_priorities": ["high", "critical"],
        # Bu önem derecesinde açık bulgu tamamlamayı engeller.
        "blocking_severities": ["critical"],
        # Ayarlanırsa test kapısı yalnız bu komutla yapılmış koşuyu kabul eder ve
        # `task verify ID` komutsuz çağrıldığında bu komut kullanılır.
        "test_command": None,
        # Bu önceliklerdeki görevler orkestratörün (Fable/Opus) ya da kullanıcının son onayını ister.
        "approval_priorities": ["critical"],
        # Açık (varsayılan): orkestratör onayı ancak çalışma modeli transcript'ten
        # doğrulanmışsa sayılır. Kapatılırsa yapılandırılmış modele güvenilir ve
        # kapı sonucu bunu "NOT verified" diye yazar.
        "require_verified_approval": True,
        # Bu önceliklerdeki yazan görevler, koruyucu hook'ların o oturumda gerçekten
        # çalıştığı gözlenmediyse yalnız kullanıcının onayıyla tamamlanır (kapalı-başarısız).
        # Diğer görevlerde eksiklik sonuçta açıkça [WARN] olarak yazılır.
        "enforce_guards_for": ["critical"],
        # Açılırsa kullanıcı onayı yalnız onay parolasıyla kabul edilir (terminal varlığı yetmez).
        "require_approval_passphrase": False,
    },
    "self_healing": {
        "max_attempts": 3,
    },
    "recovery": {
        # Bu süreden uzun nabız atmayan aktif görev "kesintiye uğramış" sayılır.
        "stale_after_minutes": 30,
    },
}


def _check_list(section: str, key: str, value, allowed: tuple[str, ...]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{section}.{key} must be a list of strings")
    bad = [v for v in value if v not in allowed]
    if bad:
        raise ConfigError(f"{section}.{key}: unknown value(s) {bad}; allowed: {', '.join(allowed)}")
    return list(value)


def _check_int(section: str, key: str, value, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{section}.{key} must be an integer between {low} and {high}")
    return value


def validate_settings(raw: dict) -> dict:
    """Ham yapılandırmadan doğrulanmış, varsayılanlarla tamamlanmış ayarlar üretir."""
    out = copy.deepcopy(DEFAULTS)
    for section in DEFAULTS:
        if section not in raw:
            continue
        value = raw[section]
        if not isinstance(value, dict):
            raise ConfigError(f"'{section}' must be an object")
        unknown = set(value) - set(DEFAULTS[section])
        if unknown:
            raise ConfigError(f"'{section}': unknown key(s) {sorted(unknown)}")
        for key, item in value.items():
            if section == "quality_gates" and key in ("require_tests", "require_verified_approval",
                                                      "require_approval_passphrase"):
                if not isinstance(item, bool):
                    raise ConfigError(f"quality_gates.{key} must be true or false")
                out[section][key] = item
            elif section == "quality_gates" and key == "review_priorities":
                out[section][key] = _check_list(section, key, item, PRIORITIES)
            elif section == "quality_gates" and key in ("approval_priorities", "enforce_guards_for"):
                out[section][key] = _check_list(section, key, item, PRIORITIES)
            elif section == "quality_gates" and key == "blocking_severities":
                out[section][key] = _check_list(section, key, item, SEVERITIES)
            elif section == "quality_gates" and key == "test_command":
                if item is not None and (
                    not isinstance(item, list) or not item or not all(isinstance(x, str) and x for x in item)
                ):
                    raise ConfigError("quality_gates.test_command must be a non-empty list of strings, e.g. "
                                      '["pytest", "-q"]')
                out[section][key] = list(item) if item is not None else None
            elif section == "self_healing" and key == "max_attempts":
                out[section][key] = _check_int(section, key, item, 0, 20)
            elif section == "recovery" and key == "stale_after_minutes":
                out[section][key] = _check_int(section, key, item, 1, 7 * 24 * 60)
    return out


def load_settings(project_dir: Path) -> dict:
    path = memory_root(project_dir) / CONFIG_FILENAME
    if not path.is_file():
        return copy.deepcopy(DEFAULTS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    try:
        return validate_settings(raw)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
