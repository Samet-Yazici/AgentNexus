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


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Görev durumu gerçek `~/.agentnexus` yerine testin geçici dizinine yazılır.

    Ortam değişkeni hem bu süreçten çağrılan `agentnexus` komutlarına hem de
    `claude -p` oturumuna (ve onun hook'larına) geçer.
    """
    monkeypatch.setenv("AGENTNEXUS_USER_DIR", str(tmp_path / "agentnexus-user"))


def state_dir(project: Path) -> Path:
    out = agentnexus("state", "show", "--project-dir", project, "--json")
    return Path(json.loads(out.stdout)["state_dir"])


def tasks_of(project: Path) -> list[dict]:
    """Görev panosu (durum dizininden, CLI üzerinden)."""
    out = agentnexus("state", "export", "--project-dir", project)
    try:
        return json.loads(out.stdout)["tasks"]
    except (ValueError, KeyError):
        return []


GIT_ENV = {"GIT_AUTHOR_NAME": "Live Test", "GIT_AUTHOR_EMAIL": "live@example.invalid",
           "GIT_COMMITTER_NAME": "Live Test", "GIT_COMMITTER_EMAIL": "live@example.invalid"}


def git(project: Path, *args: str) -> str:
    out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=project, capture_output=True, text=True,
                         env={**os.environ, **GIT_ENV})
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def make_repo(project: Path) -> None:
    """Projeyi commit'i olan bir git deposuna çevirir (AgentNexus ve Claude dosyaları yok sayılır)."""
    ignore = project / ".gitignore"
    if not ignore.exists():
        ignore.write_text(".agentnexus/\n.claude/\n__pycache__/\n", encoding="utf-8")
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-q", "--allow-empty", "-m", "base")


def agent_profile(project: Path) -> dict:
    """Projede çalışmış ajanların model çağrısı, token ve araç çağrısı sayıları (dökümlerden, salt okunur)."""
    out: dict = {}
    root = str(Path(project).resolve())
    for sub in (_global_claude_dir() / "projects").glob("*/*/subagents"):
        for t in sorted(sub.glob("agent-*.jsonl")):
            meta_path = t.with_suffix(".meta.json")
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
            calls, seen, tools, cwds = 0, set(), {}, set()
            usage = {"output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
            for line in t.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row.get("cwd"), str):
                    cwds.add(row["cwd"])
                if row.get("type") != "assistant":
                    continue
                message = row.get("message") or {}
                if message.get("id") not in seen:
                    seen.add(message.get("id"))
                    calls += 1
                    for key in usage:
                        usage[key] += (message.get("usage") or {}).get(key, 0) or 0
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tools[block["name"]] = tools.get(block["name"], 0) + 1
            if not cwds or not all(c == root or c.startswith(root + os.sep) for c in cwds):
                continue
            entry = out.setdefault(meta.get("agentType") or "unknown",
                                   {"invocations": 0, "api_calls": 0, "tool_calls": {}, **{k: 0 for k in usage}})
            entry["invocations"] += 1
            entry["api_calls"] += calls
            for key in usage:
                entry[key] += usage[key]
            for name, count in tools.items():
                entry["tool_calls"][name] = entry["tool_calls"].get(name, 0) + count
    return out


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


# Canlı koşuların toplam harcama sınırı (liste fiyatı tahmini, USD). Aşılınca kalan testler atlanır.
TOTAL_BUDGET_USD = float(os.environ.get("AGENTNEXUS_LIVE_BUDGET", "40"))
REPORT_PATH = Path(os.environ.get("AGENTNEXUS_LIVE_REPORT", "")) if os.environ.get("AGENTNEXUS_LIVE_REPORT") else None
_spent = {"usd": 0.0}


def _load_spent() -> float:
    if REPORT_PATH and REPORT_PATH.is_file():
        try:
            return sum(float(r.get("cost_usd") or 0) for r in json.loads(REPORT_PATH.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            return 0.0
    return _spent["usd"]


def record_run(entry: dict) -> None:
    """Koşu kaydını rapor dosyasına ekler (senaryo raporları buradan üretilir)."""
    _spent["usd"] += float(entry.get("cost_usd") or 0)
    if REPORT_PATH is None:
        return
    rows = []
    if REPORT_PATH.is_file():
        try:
            rows = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
        except ValueError:
            rows = []
    rows.append(entry)
    REPORT_PATH.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")


def agents_flag(*overrides: str) -> list[str]:
    """`--agents <json>`: aynı ajan tanımları CLI'den verilir; böylece koruyucu hook'lar
    `-p` modunda da etkin olur (proje düzeyi ajan dosyalarında çalışmazlar)."""
    cmd = ["agents-json"]
    if overrides:
        cmd += ["--profile", "custom"]
        for item in overrides:
            cmd += ["--model", item]
    out = agentnexus(*cmd)
    assert out.returncode == 0, out.stderr
    return ["--agents", out.stdout.strip()]


def run_claude(prompt: str, cwd: Path, *, model: str | None = None, fallback: str | None = None,
               budget_usd: float = 2.0, timeout: float = 900, extra: list[str] | None = None,
               label: str = "", kill_after: float | None = None) -> dict:
    """`claude -p` çalıştırır; JSON sonucunu, çıkış kodunu ve stderr'i döndürür.

    `kill_after`: süreci bu kadar saniye sonra öldürür (yarıda kesilen oturum senaryosu).
    """
    if _load_spent() >= TOTAL_BUDGET_USD:
        pytest.skip(f"live budget of ${TOTAL_BUDGET_USD:g} reached (spent ${_load_spent():.2f})")
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
           "--max-budget-usd", str(budget_usd), "--allowedTools", *ALLOWED_TOOLS]
    if model:
        cmd += ["--model", model]
    if fallback:
        cmd += ["--fallback-model", fallback]
    cmd += extra or []
    env = dict(os.environ, PATH=f"{VENV_BIN}{os.pathsep}{os.environ.get('PATH', '')}")
    env.pop("AGENTNEXUS_SESSION", None)
    import time
    started = time.monotonic()
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env, start_new_session=True)
    killed = False
    try:
        stdout, stderr = proc.communicate(timeout=kill_after or timeout)
    except subprocess.TimeoutExpired:
        killed = True
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            proc.kill()
        stdout, stderr = proc.communicate()
        if kill_after is None:
            raise
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        data = {"_raw": (stdout or "")[-2000:]}
    data["_exit"] = proc.returncode
    data["_stderr"] = (stderr or "")[-2000:]
    data["_killed"] = killed
    data["_duration_s"] = round(time.monotonic() - started, 1)
    cost = data.get("total_cost_usd")
    estimated = False
    if not isinstance(cost, (int, float)):
        # Maliyet raporlanmadı (ör. süreç öldürüldü): toplam sınırı güvenle korumak için
        # bu koşu, izin verilen en yüksek tutarı harcamış sayılır.
        cost, estimated = budget_usd, True
    record_run({"label": label or prompt[:60], "cwd": str(cwd), "model": model, "killed": killed,
                "exit": proc.returncode, "duration_s": data["_duration_s"],
                "cost_usd": cost, "cost_is_worst_case": estimated, "session_id": data.get("session_id"),
                "runtime_models": sorted(runtime_models(data)), "num_turns": data.get("num_turns")})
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
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
            parsed = parse_transcript(t)
            out.append({"agent": meta.get("agentType"), "depth": meta.get("spawnDepth"),
                        "models": parsed["runtime_models"]})
    return out


def subagents_of_project(project: Path) -> list[dict]:
    """Projede çalışmış tüm oturumların alt ajanları (oturum kimliği bilinmese de; ör. öldürülen süreç)."""
    from agentnexus.metrics import parse_transcript

    out = []
    root = str(Path(project).resolve())
    for sub in (_global_claude_dir() / "projects").glob("*/*/subagents"):
        for t in sorted(sub.glob("agent-*.jsonl")):
            parsed = parse_transcript(t)
            if not parsed["cwds"] or not all(c == root or c.startswith(root + os.sep) for c in parsed["cwds"]):
                continue
            meta_path = t.with_suffix(".meta.json")
            meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
            out.append({"agent": meta.get("agentType"), "depth": meta.get("spawnDepth"),
                        "finished": meta.get("finished"), "models": parsed["runtime_models"],
                        "tokens": parsed["tokens"], "started_at": parsed["started_at"],
                        "ended_at": parsed["ended_at"], "session": sub.parent.name})
    return out


def scenario_report(name: str, project: Path, results: list[dict], notes: dict | None = None) -> dict:
    """Bir senaryonun kanıtını toplar: ajanlar, doğrulanmış modeller, görev grafiği,
    dosyalar, test ve kapı sonuçları, token'lar, süre. Rapor dosyasına da yazılır."""
    tasks = tasks_of(project)
    gates_out = {}
    for t in tasks:
        r = agentnexus("task", "gates", t["id"], "--project-dir", project, "--json")
        try:
            gates_out[t["id"]] = {g["gate"]: g["status"] for g in json.loads(r.stdout)["gates"]}
        except (ValueError, KeyError):
            gates_out[t["id"]] = {"error": r.stderr[-200:]}
    subs = subagents_of_project(project)
    files = sorted(str(p.relative_to(project)) for p in project.rglob("*")
                   if p.is_file() and ".agentnexus" not in p.parts and ".claude" not in p.parts
                   and "__pycache__" not in p.parts and ".git" not in p.parts)
    report = {
        "scenario": name,
        "agents_invoked": [{k: s[k] for k in ("agent", "depth", "models", "finished")} for s in subs],
        "verified_runtime_models": sorted({m for s in subs for m in s["models"]}
                                          | {m for r in results for m in runtime_models(r)}),
        "task_graph": [{"id": t["id"], "title": t["title"], "agent": t["agent"], "state": t["state"],
                        "depends_on": t["depends_on"], "files": t["files"], "attempts": len(t["attempts"]),
                        "states": [h["to"] for h in t["history"]],
                        "kind": t.get("kind"), "claim": (t.get("claim") or {}).get("agent_type"),
                        "evidence": [(e["kind"], e.get("source"), e.get("exit_code"), e.get("reviewer"),
                                      e.get("verified_runtime_model")) for e in t["evidence"]]} for t in tasks],
        "files": files,
        "gates": gates_out,
        "tokens": {s["agent"] or "unknown": s["tokens"] for s in subs},
        "profile": agent_profile(project),
        "version": agentnexus("--version").stdout.strip(),
        "workspaces": [(t["id"], (t.get("workspace") or {}).get("mode"), bool((t.get("workspace") or {}).get(
            "integrated"))) for t in tasks],
        "duration_s": sum(r.get("_duration_s") or 0 for r in results),
        "cost_usd": sum(float(r.get("total_cost_usd") or 0) for r in results),
        "notes": notes or {},
    }
    record_run({"label": f"SCENARIO {name}", "scenario": report})
    return report
