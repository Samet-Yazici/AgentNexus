"""Claude Desktop uyumluluk testinde (macOS, 2026-11-27) bulunan kusurların regresyon testleri.

Onay doğrulaması (P0-1/P0-2) `test_approvals.py` içindedir. Burada: kalıcı proje belleği (P0-3),
bulgu yaşam döngüsü (P1-4), arka plan yürütmede yineleme önleme (P1-5), geçici çalışma alanı
algılama (P1-6) ve ölçüm raporu (P1-7).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agentnexus import metrics
from agentnexus.cli import main
from agentnexus.cli_flow import ARCH_END, ARCH_START
from agentnexus.detect import detect, temporary_workspace
from agentnexus.tasks import Board, TaskError, TaskStore

from conftest import state_file

PY = sys.executable
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
USER = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.invalid",
        "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.invalid"}
CHECK = ("import os, sys\nprint('SECRET-TOKEN-IN-TEST-OUTPUT')\n"
         "bad = [n for n in ('feature.txt',) if os.path.exists('need_feature') and not os.path.exists(n)]\n"
         "print('FAILED ' + ', '.join(bad) if bad else 'ok')\nsys.exit(1 if bad else 0)\n")


def at(minute: int = 0) -> datetime:
    return datetime(2026, 11, 27, 12, minute, tzinfo=timezone.utc)


def run(*argv) -> int:
    return main([str(a) for a in argv])


def out_json(capsys, *argv):
    capsys.readouterr()
    code = run(*argv, "--json")
    return code, json.loads(capsys.readouterr().out)


def git(cwd, *args) -> str:
    out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", env={**os.environ, **USER})
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    p = tmp_path / "repo"
    (p / "calculator").mkdir(parents=True)
    git(p, "init", "-q", "-b", "main")
    (p / "check.py").write_text(CHECK, encoding="utf-8")
    (p / "calculator" / "engine.py").write_text("VALUE = 1\n", encoding="utf-8")
    (p / ".gitignore").write_text(".agentnexus/\n", encoding="utf-8")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "base")
    assert run("init", "--project-dir", p) == 0
    assert run("config", "test-command", "--project-dir", p, "--", PY, "check.py") == 0
    assert run("config", "set", "integration.apply", "auto", "--project-dir", p) == 0
    return p


def ws(p, task_id="T-0001"):
    return p / ".agentnexus" / "worktrees" / task_id


def memory(p, name):
    return (p / ".agentnexus" / "memory" / name).read_text(encoding="utf-8")


def complete(repo, title, files, content, *extra):
    """Bir görevi baştan sona yürütür; görev kimliğini döndürür."""
    args = ["task", "add", title, "--agent", "developer", "--project-dir", repo, *extra]
    for f in files:
        args += ["--files", f]
    assert run(*args) == 0
    task_id = sorted(TaskStore(repo).load().tasks)[-1]
    assert run("task", "begin", task_id, "--project-dir", repo) == 0
    for f in files:
        (ws(repo, task_id) / f).parent.mkdir(parents=True, exist_ok=True)
        (ws(repo, task_id) / f).write_text(content, encoding="utf-8")
    assert run("task", "finish", task_id, "--project-dir", repo) == 0
    return task_id


# --- P0-3: kalıcı proje belleği -------------------------------------------------------

@needs_git
def test_test_results_are_recorded_by_the_cli_not_by_an_agent(repo):
    """Desktop: yedi görev tamamlandı, test-results.md boş kaldı. Artık her koşu CLI tarafından yazılır."""
    (repo / "need_feature").write_text("", encoding="utf-8")
    git(repo, "add", "need_feature")
    git(repo, "commit", "-q", "-m", "tests need feature.txt")
    run("task", "add", "add the feature", "--agent", "developer", "--kind", "fix", "--files", "feature.txt",
        "--project-dir", repo)
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    text = memory(repo, "test-results.md")
    assert "T-0001" in text and "baseline (before the fix)" in text and "FAILED (exit 1)" in text   # kesinti olsa da kayıtlı
    (ws(repo) / "feature.txt").write_text("x\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    lines = [l for l in memory(repo, "test-results.md").splitlines() if l.startswith("- ")]
    assert len(lines) == 2 and "PASSED" in lines[1] and "check.py" in lines[1] and "failing: feature.txt" in lines[0]
    assert "SECRET-TOKEN-IN-TEST-OUTPUT" not in memory(repo, "test-results.md")   # test çıktısı belleğe yazılmaz


@needs_git
def test_architecture_note_is_generated_from_real_project_facts(repo):
    """Desktop: architecture.md şablon olarak kaldı. Üretilen bölüm ajan davranışına bağlı değildir."""
    arch = repo / ".agentnexus" / "memory" / "architecture.md"
    assert "Not scanned yet" in arch.read_text(encoding="utf-8")
    run("task", "add", "add history module", "--agent", "developer", "--files", "calculator/history.py",
        "--project-dir", repo)
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    text = arch.read_text(encoding="utf-8")
    assert "Not scanned yet" not in text and ARCH_START in text and ARCH_END in text       # ilk değişiklikten ÖNCE dolu
    assert "`calculator/` (1 files): `engine.py`" in text and "check.py" in text and "one git worktree per task" in text
    arch.write_text(text.replace(ARCH_START, "## Design notes\n\nWritten by the architect.\n\n" + ARCH_START),
                    encoding="utf-8")
    (ws(repo) / "calculator" / "history.py").write_text("H = []\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    text = arch.read_text(encoding="utf-8")
    assert "Written by the architect." in text                                              # elle yazılan korunur
    assert "`calculator/` (2 files)" in text and "history.py" in text
    assert "- T-0001 (developer) add history module: `calculator/history.py`" in text
    assert text.count(ARCH_START) == 1
    before = arch.read_bytes()
    run("task", "add", "noop", "--agent", "developer", "--files", "z.txt", "--project-dir", repo)
    run("task", "begin", "T-0002", "--project-dir", repo)
    assert arch.read_bytes() == before                                                      # değişiklik yoksa yeniden yazılmaz


@needs_git
def test_progress_is_written_at_completion_and_memory_is_never_committed(repo):
    complete(repo, "add a", ["a.txt"], "a\n")
    assert "T-0001 completed: add a" in memory(repo, "progress.md")
    tracked = git(repo, "ls-tree", "-r", "--name-only", "agentnexus/integration")
    assert ".agentnexus" not in tracked                                                     # bellek notları commit'lenmez


# --- P1-4: bulgu yaşam döngüsü -----------------------------------------------------------

@needs_git
def test_finding_of_a_completed_task_is_closed_by_a_linked_corrective_task(repo, capsys):
    """Desktop: tamamlanmış görevlerin bulguları açık kaldı; düzeltme görevleri onları kapatamadı."""
    first = complete(repo, "engine", ["calculator/engine.py"], "VALUE = 2\n")
    assert run("task", "finding", first, "--severity", "medium", "--summary", "negative zero is printed as -0",
               "--project-dir", repo) == 1                                                  # tamamlanmış göreve bulgu eklenmez
    capsys.readouterr()
    # Bulgu görev açıkken kaydedilir (inceleme sırasında); görev sonra tamamlanır.
    run("task", "add", "gui", "--agent", "developer", "--files", "calculator/gui.py", "--project-dir", repo)
    run("task", "begin", "T-0002", "--project-dir", repo)
    assert run("task", "finding", "T-0002", "--severity", "medium", "--summary", "percent button missing",
               "--project-dir", repo) == 0
    (ws(repo, "T-0002") / "calculator" / "gui.py").write_text("GUI = 1\n", encoding="utf-8")
    assert run("task", "finish", "T-0002", "--project-dir", repo) == 0
    before = json.loads(state_file(repo, "tasks.json").read_text(encoding="utf-8"))["tasks"][1]

    assert run("task", "resolve", "T-0002", "F-1", "--note", "done, trust me", "--project-dir", repo) == 1
    assert "closed by a later corrective task" in capsys.readouterr().err                   # kanıtsız kapatılamaz

    fix = complete(repo, "add percent button", ["calculator/gui.py"], "GUI = 2\n", "--fixes", "T-0002:F-1")
    after = TaskStore(repo).load().get("T-0002")
    finding = after.findings[0]
    assert finding["status"] == "resolved" and finding["resolved_by"]["task"] == fix
    assert finding["resolved_by"]["test"] and finding["resolved_by"]["commit"]              # doğrulanmış kanıt bağlantısı
    assert finding["summary"] == "percent button missing" and finding["at"] == before["findings"][0]["at"]
    assert after.evidence == before["evidence"] and after.state == "completed"              # kanıt ve onaylar değişmedi
    assert any("finding F-1 resolved by " + fix in h["note"] for h in after.history)
    code, shown = out_json(capsys, "task", "show", fix, "--project-dir", repo)
    assert shown["fixes"] == ["T-0002:F-1"]


def board_with_finding() -> Board:
    b = Board()
    b.add("original", now=at(), agent="developer", files=["a.py"], requires_tests=False)
    b.start("T-0001", session="s", now=at(1))
    b.add_finding("T-0001", severity="low", summary="rough edge", agent="reviewer", now=at(2))
    b.complete("T-0001", __import__("agentnexus.settings", fromlist=["x"]).validate_settings({}), session="s", now=at(3))
    return b


def test_only_a_completed_later_task_can_close_a_finding():
    b = board_with_finding()
    b.add("corrective", now=at(4), agent="developer", files=["a.py"], requires_tests=False, fixes=["T-0001:F-1"])
    with pytest.raises(TaskError, match="has completed"):
        b.resolve_finding("T-0001", "F-1", note="x", now=at(5), by="T-0002")               # henüz tamamlanmadı
    with pytest.raises(TaskError, match="own finding"):
        b.resolve_finding("T-0001", "F-1", note="x", now=at(5), by="T-0001")
    with pytest.raises(TaskError, match="invalid finding reference"):
        b.add("bad", now=at(5), fixes=["T-0001"])
    with pytest.raises(TaskError, match="no finding"):
        b.add("bad", now=at(5), fixes=["T-0001:F-9"])
    b.start("T-0002", session="s", now=at(6))
    settings = __import__("agentnexus.settings", fromlist=["x"]).validate_settings({})
    b.complete("T-0002", settings, session="s", now=at(7))
    finding = b.get("T-0001").findings[0]
    assert finding["status"] == "resolved" and finding["resolved_by"] == {
        "task": "T-0002", "completed_at": finding["resolved_by"]["completed_at"], "test": None, "commit": None}


def test_a_task_completed_before_the_finding_cannot_be_its_fix():
    b = Board()
    settings = __import__("agentnexus.settings", fromlist=["x"]).validate_settings({})
    b.add("earlier", now=at(), requires_tests=False)
    b.start("T-0001", session="s", now=at(1))
    b.complete("T-0001", settings, session="s", now=at(2))
    b.add("later", now=at(3), requires_tests=False)
    b.start("T-0002", session="s", now=at(4))
    b.add_finding("T-0002", severity="low", summary="x", agent=None, now=at(5))
    b.complete("T-0002", settings, session="s", now=at(6))
    with pytest.raises(TaskError, match="before the finding was recorded"):
        b.resolve_finding("T-0002", "F-1", note="x", now=at(7), by="T-0001")


# --- P1-5: arka plan yürütme: aynı iş iki kez devredilmez -------------------------------------

@needs_git
def test_a_task_claimed_by_an_agent_cannot_be_begun_again(repo, capsys):
    """Desktop orkestratörü arka planda çalıştırır; yeniden başlatılan bir orkestratör aynı görevi
    ikinci bir ajana veremez."""
    run("task", "add", "a", "--agent", "developer", "--files", "a.txt", "--project-dir", repo)
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0                       # henüz kimse üstlenmedi: paket yenilenir
    payload = {"cwd": str(repo), "session_id": "s1", "agent_id": "dev-1", "agent_type": "nexus-developer",
               "tool_input": {"file_path": str(ws(repo) / "a.txt")}}
    assert subprocess.run([PY, "-m", "agentnexus", "hook", "guard-write"], input=json.dumps(payload).encode(),
                          cwd=repo, capture_output=True).returncode == 0
    capsys.readouterr()
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 6
    assert "already being worked on in this round by nexus-developer" in capsys.readouterr().out
    assert run("brief", "--project-dir", repo) == 0
    assert "being worked on by nexus-developer dev-1" in capsys.readouterr().out
    assert run("task", "attempt", "T-0001", "--note", "agent was interrupted", "--project-dir", repo) == 0
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0                       # yeni tur: yeniden devredilebilir


# --- P1-6: geçici çalışma alanı -------------------------------------------------------------

def test_claude_desktop_scratch_workspace_is_detected(tmp_path):
    scratch = tmp_path / "Library" / "Application Support" / "Claude" / "scratch-workspaces" / "a1" / "b2" / "scratch-x"
    scratch.mkdir(parents=True)
    found = temporary_workspace(scratch)
    assert found["kind"] == "desktop-scratch" and "temporary scratch workspace" in found["reason"]
    assert detect(scratch)["temporary_workspace"]["kind"] == "desktop-scratch"
    assert temporary_workspace(tmp_path / "plain")["kind"] == "system-temp"                 # pytest dizini sistem geçici dizininde
    permanent = Path("C:/projects/app" if os.name == "nt" else "/opt/projects/app")
    assert temporary_workspace(permanent) is None


def test_init_in_a_desktop_scratch_workspace_needs_an_explicit_choice(tmp_path, capsys):
    scratch = tmp_path / "Claude" / "scratch-workspaces" / "a1" / "scratch-x"
    scratch.mkdir(parents=True)
    assert run("init", "--project-dir", scratch) == 1
    err = capsys.readouterr().err
    assert "Nothing was created" in err and "permanent project directory" in err and "--allow-temporary" in err
    assert not (scratch / ".agentnexus").exists()                                            # sessizce kurulmadı
    assert run("init", "--project-dir", scratch, "--allow-temporary") == 0
    assert (scratch / ".agentnexus" / "config.json").is_file()
    capsys.readouterr()
    assert run("init", "--project-dir", scratch) == 0                                        # var olan proje engellenmez, taşınmaz
    assert run("brief", "--project-dir", scratch) == 0
    assert "WARNING: this is a temporary scratch workspace" in capsys.readouterr().out


# --- P1-7: ölçüm raporu ---------------------------------------------------------------------

def test_metrics_summary_reports_cache_tokens_calls_and_duration_separately(project, capsys):
    run("init", "--project-dir", project)
    for agent, calls, tokens, duration in (
            ("nexus-orchestrator", 16, {"input_tokens": 322, "output_tokens": 10021, "cache_creation_input_tokens": 39832,
                                        "cache_read_input_tokens": 420860}, 377.5),
            ("nexus-developer", 5, {"input_tokens": 10, "output_tokens": 3017, "cache_creation_input_tokens": 13274,
                                    "cache_read_input_tokens": 55706}, 27.6)):
        metrics.record(project, "agent_invocation", source=metrics.TRANSCRIPT_SOURCE, agent=agent, agent_id=f"id-{agent}",
                       runtime_models=["claude-fable-5-1"], tokens=tokens, messages=calls, duration_s=duration)
    metrics.record(project, "agent_invocation_reported", agent="nexus-reviewer", agent_id="r1")
    code, data = out_json(capsys, "metrics", "summary", "--project-dir", project)
    orch = data["agents"]["nexus-orchestrator"]
    assert orch["model_calls"] == 16 and orch["tokens"]["cache_read_input_tokens"] == 420860
    assert orch["tokens"]["cache_creation_input_tokens"] == 39832 and orch["duration_s"] == 377.5
    assert data["agents"]["nexus-reviewer"]["model_calls"] is None                          # dökümü yok: bilinmiyor, 0 değil
    assert data["totals"]["model_calls"] == 21 and data["totals"]["tokens"]["cache_read_input_tokens"] == 476566
    assert data["totals"]["tokens"]["output_tokens"] == 13038 and data["totals"]["agent_duration_s"] == 405.1
    assert data["cost_usd"] is None and data["remaining_quota"] is None and "cost_usd" in data["unavailable"]
    assert run("metrics", "summary", "--project-dir", project) == 0
    text = capsys.readouterr().out
    assert "model calls=16 | tokens: input=322 output=10021 cache-read=420860 cache-write=39832 | agent time=378s" in text
    assert "tokens unavailable" in text and "Cost: unknown" in text and "Remaining quota: unknown" in text


# --- P0-2: kullanıcı onayı gerçekten gerektiğinde yönerge -----------------------------------

@needs_git
def test_unverified_approval_prints_the_exact_external_terminal_command(repo, capsys):
    run("task", "add", "core", "--agent", "developer", "--priority", "critical", "--files", "a.txt", "--project-dir", repo)
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve", "--project-dir", repo)
    run("task", "review", "T-0001", "--reviewer", "orchestrator", "--verdict", "approve", "--project-dir", repo)
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 3                      # döküm yok: onay doğrulanamadı
    out = capsys.readouterr().out
    assert "unverified" in out and "terminal application outside Claude" in out
    assert f"agentnexus task approve T-0001 --project-dir" in out and repo.name in out
    assert TaskStore(repo).load().get("T-0001").state != "completed"                        # kapı gevşetilmedi
