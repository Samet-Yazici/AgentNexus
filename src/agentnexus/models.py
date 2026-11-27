"""Model doğrulama: yapılandırılan modeller gerçekten çalışıyor mu?

- **Statik** denetim: değerin Claude Code'un kabul ettiği biçimde olması
  (takma ad ya da `claude-…` tam kimliği). Ağa çıkmaz, hesap bilgisi vermez.
- **Canlı** yoklama (isteğe bağlı): `claude -p --model M --output-format json`
  ile tek turluk bir istek. Yanıttaki `modelUsage` anahtarları **gerçekten
  çalışan** modeli verir; `is_error`/`api_error_status` erişilemezliği gösterir.
  Bu yoklama hesabınızdan kullanım düşer; asla kendiliğinden çalışmaz.

Kalan kota: Claude Code bunu yalnız statusline girdisinde (`rate_limits`)
gösterir; AgentNexus statusline yapılandırmaz, bu yüzden kota **bilinmiyor**
olarak raporlanır. Uydurulmaz.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time

from agentnexus.profiles import is_valid_model, model_family

PROBE_PROMPT = "Reply with the single word OK."
QUOTA_UNKNOWN = {
    "available": False,
    "value": None,
    "reason": "Claude Code exposes remaining usage only to status line commands (rate_limits); "
              "AgentNexus does not install a status line, so remaining quota is unknown.",
}


class ProbeError(RuntimeError):
    pass


def static_check(models: dict[str, str]) -> list[dict]:
    out = []
    for role, model in sorted(models.items()):
        out.append({
            "role": role,
            "model": model,
            "valid_format": is_valid_model(model),
            "family": model_family(model),
        })
    return out


def parse_probe_output(text: str, requested: str) -> dict:
    """`claude -p --output-format json` çıktısını yorumlar (saf fonksiyon, test edilebilir)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"requested": requested, "available": False, "runtime_models": [],
                "error": f"unparseable output: {exc}"}
    if not isinstance(data, dict):
        return {"requested": requested, "available": False, "runtime_models": [], "error": "unexpected output"}
    usage = data.get("modelUsage") if isinstance(data.get("modelUsage"), dict) else {}
    runtime = sorted(usage)
    is_error = bool(data.get("is_error"))
    status = data.get("api_error_status")
    available = not is_error and bool(runtime)
    family = model_family(requested)
    matches = available and (family is None or any(model_family(m) == family for m in runtime))
    result = {
        "requested": requested,
        "available": available,
        "runtime_models": runtime,
        "runtime_matches_request": matches,
        "api_error_status": status,
        "error": None,
    }
    if is_error:
        msg = data.get("result")
        result["error"] = (msg[:300] if isinstance(msg, str) else "error") + (f" (HTTP {status})" if status else "")
        # 429: kullanım sınırı. Claude Code'un yedek model zinciri bu durumda devreye girmez.
        result["rate_limited"] = status == 429
    return result


def live_probe(model: str, timeout: float = 180.0) -> dict:
    """Tek turluk canlı yoklama. Oturum kaydedilmez; yapılandırma değiştirilmez."""
    exe = shutil.which("claude")
    if exe is None:
        raise ProbeError("'claude' executable not found on PATH")
    if not is_valid_model(model):
        raise ProbeError(f"invalid model value {model!r}")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agentnexus-probe-") as tmp:
        try:
            proc = subprocess.run(
                [exe, "-p", PROBE_PROMPT, "--model", model, "--output-format", "json",
                 "--no-session-persistence", "--max-turns", "1"],
                cwd=tmp, capture_output=True, text=True, timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProbeError(f"probe for {model!r} timed out after {timeout:g}s") from exc
    result = parse_probe_output(proc.stdout, model)
    result["duration_s"] = round(time.monotonic() - started, 3)
    if result["error"] is None and not result["available"]:
        result["error"] = (proc.stderr or "no model usage reported").strip()[:300]
    return result
