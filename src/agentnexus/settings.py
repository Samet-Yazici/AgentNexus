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
        # Hata düzeltme görevleri (`--kind fix`) için "önce kırmızı, sonra yeşil":
        # geçen koşudan önce aynı görevde kaydedilmiş başarısız bir koşu aranır.
        "require_reproduction_for_fixes": True,
        # Var olan bir test dosyasını değiştiren/silen görev, önceliği ne olursa olsun
        # bağımsız inceleme ister (zayıflatılmış test kapıyı sessizce geçmesin).
        "review_when_tests_change": True,
        # Test dosyası sayılan yol kalıpları (fnmatch; yol ya da dosya adı üzerinde).
        "test_globs": ["test_*.py", "*_test.py", "tests/*", "test/*", "*.test.*", "*.spec.*", "*_test.go",
                       "*Test.java", "*Tests.cs", "spec/*"],
    },
    "workspace": {
        # auto: git deposu uygunsa görev başına worktree, değilse ortak ağaç.
        "mode": "auto",
        # Her çalışma alanına bağlanacak izlenmeyen yollar (ör. node_modules, .venv).
        "link": [],
        # Görev içeriği sayılmayacak ek yol kalıpları (git glob; yerleşik önbellek listesine eklenir).
        "exclude": [],
        # on-complete: bütünleşen görevin TEMİZ worktree'si kaldırılır (dal kalır).
        "cleanup": "on-complete",
        # AgentNexus'un yerel commit'lerinde kullandığı, açıkça ayrı kimlik.
        "commit_name": "AgentNexus",
        "commit_email": "agentnexus@users.noreply.invalid",
    },
    "integration": {
        # manual: doğrulanmış iş `agentnexus/integration` dalında bekler; kullanıcı
        # `agentnexus integrate --apply` ile dalına alır. auto: her tamamlanan
        # görevden sonra yalnız ileri-sarma ile, yerel değişiklikleri ezmeden uygulanır.
        "apply": "manual",
    },
    "state": {
        # user: durum proje dışında (~/.agentnexus/projects/…); project: .agentnexus/ içinde.
        "location": "user",
    },
    "self_healing": {
        "max_attempts": 3,
    },
    "recovery": {
        # Bu süreden uzun nabız atmayan aktif görev "kesintiye uğramış" sayılır.
        "stale_after_minutes": 30,
    },
    # Proje bazlı öğrenme (learning.py). Kurallar yalnız tavsiyedir; kalite kapılarını etkilemez.
    "learning": {
        "enabled": True,
        "auto_activate": True,
        # Bir modelin yazdığı metin (ajan notu, bulgu özeti) kullanıcı onaylamadan etkinleşmez.
        "auto_activate_agent_text": False,
        "packet_budget_tokens": 300,
        "max_rules_per_packet": 6,
    },
}


_CHOICES: dict[str, dict[str, tuple[str, ...]]] = {
    "workspace": {"mode": ("auto", "worktree", "shared"), "cleanup": ("on-complete", "manual")},
    "integration": {"apply": ("manual", "auto")},
    "state": {"location": ("user", "project")},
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
            if section in _CHOICES and key in _CHOICES[section]:
                if item not in _CHOICES[section][key]:
                    raise ConfigError(f"{section}.{key} must be one of: {', '.join(_CHOICES[section][key])}")
                out[section][key] = item
            elif section == "workspace" and key in ("commit_name", "commit_email"):
                if not isinstance(item, str) or not item.strip() or "\n" in item or len(item) > 200:
                    raise ConfigError(f"workspace.{key} must be a non-empty single-line string")
                out[section][key] = item.strip()
            elif (section, key) in (("workspace", "link"), ("workspace", "exclude"),
                                    ("quality_gates", "test_globs")):
                if not isinstance(item, list) or not all(isinstance(x, str) and x.strip() for x in item):
                    raise ConfigError(f"{section}.{key} must be a list of non-empty strings")
                if key == "link":
                    for rel in item:
                        parts = rel.replace("\\", "/").split("/")
                        if rel.startswith(("/", "\\")) or ".." in parts or ":" in rel or parts[0] in (".git", ".agentnexus"):
                            raise ConfigError(f"workspace.link: {rel!r} must be a relative path inside the project")
                out[section][key] = [x.strip() for x in item]
            elif section == "quality_gates" and key in ("require_tests", "require_verified_approval",
                                                        "require_approval_passphrase",
                                                        "require_reproduction_for_fixes",
                                                        "review_when_tests_change"):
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
            elif section == "learning" and key in ("enabled", "auto_activate", "auto_activate_agent_text"):
                if not isinstance(item, bool):
                    raise ConfigError(f"learning.{key} must be true or false")
                out[section][key] = item
            elif section == "learning" and key == "packet_budget_tokens":
                out[section][key] = _check_int(section, key, item, 0, 4000)
            elif section == "learning" and key == "max_rules_per_packet":
                out[section][key] = _check_int(section, key, item, 0, 50)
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
