"""Canlı Claude Code testleri için yardımcılar ve fixture'lar.

Bu testler gerçek `claude` CLI'sini ve hesabınızın kullanımını harcar. Yalnız
`AGENTNEXUS_LIVE=1` ile çalışırlar. Global Claude Code yapılandırmasına yazmazlar:
AgentNexus her testte geçici bir projeye *proje kapsamında* kurulur ve her testin
sonunda global yapılandırmanın özeti değişmemiş olmalıdır.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

LIVE = os.environ.get("AGENTNEXUS_LIVE") == "1"
REAL_HOME = Path(os.path.expanduser("~"))
VENV_BIN = Path(sys.executable).parent

@pytest.fixture(autouse=True)
def isolated_home():
    """Kök conftest HOME'u geçici dizine çevirir; canlı testlerde gerçek kimlik
    doğrulaması için gerçek HOME gerekir. Bu sürüm onu geçersiz kılar."""
    return REAL_HOME


def _global_claude_dir() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else REAL_HOME / ".claude"


def global_config_fingerprint() -> dict[str, str]:
    """Kullanıcının global yapılandırmasının özeti (yalnız okunur)."""
    root = _global_claude_dir()
    out: dict[str, str] = {}
    for name in ("settings.json", "settings.local.json", "CLAUDE.md", "keybindings.json"):
        p = root / name
        out[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "-"
    for sub in ("agents", "skills", "commands"):
        d = root / sub
        if d.is_dir():
            for p in sorted(d.rglob("*")):
                if p.is_file():
                    out[f"{sub}/{p.relative_to(d)}"] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


@pytest.fixture
def guard_global_config():
    if not LIVE:
        yield
        return
    before = global_config_fingerprint()
    yield
    after = global_config_fingerprint()
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert not changed, f"global Claude Code configuration changed: {changed}"


def agentnexus(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(VENV_BIN / "agentnexus"), *map(str, args)], capture_output=True, text=True,
                          cwd=cwd, check=False)


@pytest.fixture
def live_project(tmp_path, guard_global_config):
    """AgentNexus'un proje kapsamında kurulu olduğu boş bir geçici proje."""
    if shutil.which("claude") is None:
        pytest.skip("'claude' not on PATH")
    project = tmp_path / "proj"
    project.mkdir()
    r = agentnexus("install", "--scope", "project", "--project-dir", project)
    assert r.returncode == 0, r.stderr
    return project


ALLOWED_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Agent", "Skill",
                 "Bash(agentnexus *)", "Bash(git *)", "Bash(python3 *)", "Bash(ls *)", "Bash(cat *)"]


def run_claude(prompt: str, cwd: Path, *, model: str | None = None, fallback: str | None = None,
               budget_usd: float = 2.0, timeout: float = 900, extra: list[str] | None = None) -> dict:
    """`claude -p` çalıştırır; JSON sonucunu, çıkış kodunu ve stderr'i döndürür."""
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
           "--max-budget-usd", str(budget_usd), "--allowedTools", *ALLOWED_TOOLS]
    if model:
        cmd += ["--model", model]
    if fallback:
        cmd += ["--fallback-model", fallback]
    cmd += extra or []
    env = dict(os.environ, PATH=f"{VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}")
    env.pop("AGENTNEXUS_SESSION", None)
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env, check=False)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        data = {"_raw": proc.stdout[-2000:]}
    data["_exit"] = proc.returncode
    data["_stderr"] = proc.stderr[-2000:]
    return data


def runtime_models(result: dict) -> set[str]:
    usage = result.get("modelUsage")
    return set(usage) if isinstance(usage, dict) else set()


def families(result: dict) -> set[str]:
    out = set()
    for m in runtime_models(result):
        for fam in ("fable", "opus", "sonnet", "haiku"):
            if f"-{fam}-" in f"-{m}-" or m.startswith(f"claude-{fam}"):
                out.add(fam)
    return out


def session_subagents(result: dict) -> list[dict]:
    """Oturumun alt ajanları (Claude Code çalışma verisinden, salt-okunur):
    tür, iç içe derinlik ve transcript'teki gerçek modeller."""
    from agentnexus.metrics import parse_transcript

    sid = result.get("session_id")
    if not isinstance(sid, str):
        return []
    out = []
    for sub in (_global_claude_dir() / "projects").glob(f"*/{sid}/subagents"):
        for t in sorted(sub.glob("agent-*.jsonl")):
            meta_path = t.with_suffix(".meta.json")
            meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
            parsed = parse_transcript(t)
            out.append({"agent": meta.get("agentType"), "depth": meta.get("spawnDepth"),
                        "models": parsed["runtime_models"]})
    return out
