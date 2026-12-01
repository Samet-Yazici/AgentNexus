"""Görev çalışma alanları: worktree, commit'e bağlı kanıt, kapsam, bütünleştirme, kırmızı→yeşil.

Gerçek git depolarıyla, model çağrısı olmadan koşar.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from agentnexus import workspace
from agentnexus.cli import main
from agentnexus.tasks import TaskStore

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")

CHECK = '''import os, sys
req = [l.strip() for l in open("required.txt")] if os.path.exists("required.txt") else []
bad = [r for r in req if r and not os.path.exists(r)]
if os.path.exists("exclusive") and os.path.exists("a.txt") and os.path.exists("b.txt"):
    bad.append("a.txt and b.txt together")
if os.environ.get("MAKE_CACHE") or os.path.exists("make_cache"):
    os.makedirs("__pycache__", exist_ok=True)
    open("__pycache__/x.pyc", "w").write("cache")
print("FAILED " + ", ".join(bad) if bad else "ok")
sys.exit(1 if bad else 0)
'''
USER = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.invalid",
        "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.invalid"}


def git(cwd, *args) -> str:
    out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", env={**os.environ, **USER})
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def run(*argv) -> int:
    return main([str(a) for a in argv])


def out_json(capsys, *argv):
    capsys.readouterr()
    code = run(*argv, "--json")
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Commit'i olan, AgentNexus'un başlatıldığı ve test komutu sabitlenmiş bir git projesi."""
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    p = tmp_path / "repo"
    p.mkdir()
    git(p, "init", "-q", "-b", "main")
    (p / "check.py").write_text(CHECK, encoding="utf-8")
    (p / "README.md").write_text("# demo\n", encoding="utf-8")
    (p / ".gitignore").write_text(".agentnexus/\n", encoding="utf-8")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "base")
    assert run("init", "--project-dir", p) == 0
    assert run("config", "test-command", "--project-dir", p, "--", sys.executable, "check.py") == 0
    return p


def ws(p, task_id="T-0001"):
    return p / ".agentnexus" / "worktrees" / task_id


def set_config(p, **sections):
    path = p / ".agentnexus" / "config.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for name, values in sections.items():
        raw[name] = {**raw.get(name, {}), **values}
    path.write_text(json.dumps(raw), encoding="utf-8")


def add(p, title, *files, extra=()):
    args = ["task", "add", title, "--project-dir", p]
    for f in files:
        args += ["--files", f]
    assert run(*args, *extra) == 0


# --- başlatma -----------------------------------------------------------------

def test_begin_creates_an_isolated_worktree_and_a_packet(repo, capsys):
    add(repo, "add feature", "feature.txt", extra=("--description", "create feature.txt"))
    code, data = out_json(capsys, "task", "begin", "--project-dir", repo)
    assert code == 0
    info = data["started"][0]
    assert info["workspace"]["mode"] == "worktree" and info["workspace"]["branch"] == "agentnexus/T-0001"
    path = ws(repo)
    assert path.is_dir() and (path / "check.py").is_file()
    assert git(path, "branch", "--show-current") == "agentnexus/T-0001"
    assert git(repo, "branch", "--show-current") == "main"                 # kullanıcının dalı değişmedi
    assert git(repo, "status", "--porcelain") == ""                        # ana ağaç temiz
    packet = (repo / ".agentnexus" / "packets" / "T-0001.md").read_text(encoding="utf-8")
    assert str(path) in packet and "create feature.txt" in packet and "`feature.txt`" in packet
    assert "check.py" in packet and "agentnexus task verify T-0001" in packet


def test_the_same_branch_cannot_be_open_in_two_worktrees(repo):
    add(repo, "a", "a.txt")
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    out = subprocess.run(["git", "worktree", "add", str(repo / "second"), "agentnexus/T-0001"], cwd=repo,
                         capture_output=True, text=True)
    assert out.returncode != 0 and "already" in out.stderr


def test_non_git_project_uses_the_shared_directory_and_says_why(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    p = tmp_path / "plain"
    p.mkdir()
    run("init", "--project-dir", p)
    add(p, "a", "a.txt")
    code, data = out_json(capsys, "task", "begin", "--project-dir", p)
    assert code == 0 and data["started"][0]["workspace"] == {"mode": "shared",
                                                             "reason": "the project is not a git repository"}
    assert run("brief", "--project-dir", p) == 0
    assert "shared project directory (the project is not a git repository)" in capsys.readouterr().out


def test_uncommitted_user_changes_in_scope_are_never_touched(repo, capsys):
    (repo / "README.md").write_text("# demo\nmy unsaved work\n", encoding="utf-8")
    add(repo, "edit readme", "README.md")
    code, data = out_json(capsys, "task", "begin", "--project-dir", repo)
    assert code == 0
    assert data["started"][0]["workspace"]["mode"] == "shared"
    assert "uncommitted changes" in data["started"][0]["workspace"]["reason"]
    assert (repo / "README.md").read_text(encoding="utf-8") == "# demo\nmy unsaved work\n"
    assert not ws(repo).exists()


def test_forced_worktree_mode_refuses_instead_of_falling_back(repo, capsys):
    set_config(repo, workspace={"mode": "worktree"})
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    add(repo, "edit readme", "README.md")
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 1
    assert "workspace.mode is 'worktree' but" in capsys.readouterr().out
    assert TaskStore(repo).load().get("T-0001").state == "pending"          # görev başlamış sayılmaz


# --- bitirme ve bütünleştirme -----------------------------------------------------

def test_finish_commits_integrates_and_leaves_the_user_branch_alone(repo, capsys):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("hello\n", encoding="utf-8")
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    out = capsys.readouterr().out
    assert "Completed T-0001" in out and "integrated:" in out and "integrate --apply" in out
    assert not (repo / "feature.txt").exists()                               # kullanıcının ağacı değişmedi
    assert git(repo, "log", "-1", "--format=%s", "main") == "base"
    assert git(repo, "log", "-1", "--format=%an <%ae>|%s", "agentnexus/integration") == \
        "AgentNexus <agentnexus@users.noreply.invalid>|T-0001: add feature"
    assert git(repo, "show", "agentnexus/integration:feature.txt") == "hello"
    task = TaskStore(repo).load().get("T-0001")
    assert task.state == "completed" and task.workspace["integrated"] and task.workspace["removed"] is True
    assert not ws(repo).exists()                                             # temiz worktree kaldırıldı, dal duruyor
    assert "agentnexus/T-0001" in git(repo, "branch", "--list", "agentnexus/*")
    assert "T-0001 completed: add feature" in (repo / ".agentnexus" / "memory" / "progress.md").read_text("utf-8")

    capsys.readouterr()
    assert run("integrate", "--project-dir", repo) == 0
    assert "1 integrated commit(s)" in capsys.readouterr().out
    assert run("integrate", "--apply", "--project-dir", repo) == 0
    assert (repo / "feature.txt").read_text(encoding="utf-8") == "hello\n"
    assert git(repo, "log", "-1", "--format=%s", "main") == "T-0001: add feature"


def test_auto_apply_fast_forwards_and_keeps_unrelated_uncommitted_work(repo, capsys):
    set_config(repo, integration={"apply": "auto"})
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (repo / "README.md").write_text("# demo\nunsaved, unrelated\n", encoding="utf-8")   # başladıktan sonra
    (ws(repo) / "feature.txt").write_text("hello\n", encoding="utf-8")
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert "applied to your branch (fast-forward)" in capsys.readouterr().out
    assert (repo / "feature.txt").is_file()
    assert (repo / "README.md").read_text(encoding="utf-8") == "# demo\nunsaved, unrelated\n"


def test_apply_never_overwrites_uncommitted_changes_to_the_same_file(repo, capsys):
    set_config(repo, integration={"apply": "auto"})
    add(repo, "edit readme", "README.md")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "README.md").write_text("# demo\nfrom the agent\n", encoding="utf-8")
    (repo / "README.md").write_text("# demo\nfrom the user, unsaved\n", encoding="utf-8")
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0       # görev tamamlandı…
    out = capsys.readouterr().out
    assert "NOT applied to your branch" in out                                # …ama dala uygulanmadı
    assert (repo / "README.md").read_text(encoding="utf-8") == "# demo\nfrom the user, unsaved\n"
    assert git(repo, "log", "-1", "--format=%s", "main") == "base"
    assert run("integrate", "--apply", "--project-dir", repo) == 1
    assert "not applied" in capsys.readouterr().out
    assert (repo / "README.md").read_text(encoding="utf-8") == "# demo\nfrom the user, unsaved\n"


def test_changes_outside_the_declared_files_fail_the_scope_gate(repo, capsys):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("hello\n", encoding="utf-8")
    (ws(repo) / "sneaky.txt").write_text("written with a shell command\n", encoding="utf-8")
    before = git(repo, "rev-parse", "agentnexus/integration")
    code, data = out_json(capsys, "task", "finish", "T-0001", "--project-dir", repo)
    scope = next(g for g in data["results"][0]["gates"] if g["gate"] == "scope")
    assert code == 3 and scope["status"] == "fail" and "sneaky.txt" in scope["detail"]
    assert git(repo, "rev-parse", "agentnexus/integration") == before        # hiçbir şey bütünleşmedi
    assert run("task", "scope", "T-0001", "--add", "sneaky.txt", "--project-dir", repo) == 0
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert git(repo, "show", "agentnexus/integration:sneaky.txt") == "written with a shell command"


def test_parallel_tasks_work_in_separate_trees_and_integrate_one_by_one(repo, capsys):
    add(repo, "a", "a.txt")
    add(repo, "b", "b.txt")
    code, data = out_json(capsys, "task", "begin", "--project-dir", repo)     # hazır grubun tamamı
    assert code == 0 and [i["id"] for i in data["started"]] == ["T-0001", "T-0002"]
    (ws(repo, "T-0001") / "a.txt").write_text("a\n", encoding="utf-8")
    (ws(repo, "T-0002") / "b.txt").write_text("b\n", encoding="utf-8")
    assert not (ws(repo, "T-0002") / "a.txt").exists()                         # biri diğerinin işini görmez
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "T-0002", "--project-dir", repo) == 0
    out = capsys.readouterr().out
    assert "post-merge tests passed" in out                                    # ikincisi birleşik hâlde yeniden doğrulandı
    assert git(repo, "ls-tree", "--name-only", "agentnexus/integration").split() == \
        [".gitignore", "README.md", "a.txt", "b.txt", "check.py"]
    assert git(repo, "log", "--format=%s", "main..agentnexus/integration").splitlines() == ["T-0002: b", "T-0001: a"]


def test_work_that_passes_alone_but_fails_together_is_not_integrated(repo, capsys):
    (repo / "exclusive").write_text("", encoding="utf-8")
    git(repo, "add", "exclusive")
    git(repo, "commit", "-q", "-m", "rule: a.txt and b.txt must not both exist")
    add(repo, "a", "a.txt")
    add(repo, "b", "b.txt")
    run("task", "begin", "--project-dir", repo)
    (ws(repo, "T-0001") / "a.txt").write_text("a\n", encoding="utf-8")
    (ws(repo, "T-0002") / "b.txt").write_text("b\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    tip = git(repo, "rev-parse", "agentnexus/integration")
    capsys.readouterr()
    assert run("task", "finish", "T-0002", "--project-dir", repo) == 5
    out = capsys.readouterr().out
    assert "passes alone but FAILS together" in out and "the merge was undone" in out
    assert git(repo, "rev-parse", "agentnexus/integration") == tip
    task = TaskStore(repo).load().get("T-0002")
    assert task.state == "testing" and task.evidence[-1]["phase"] == "integration"


def test_merge_conflict_stops_with_its_own_exit_code_and_sync_shows_it(repo, capsys):
    add(repo, "edit readme", "README.md")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "README.md").write_text("# demo\nagent line\n", encoding="utf-8")
    (repo / "README.md").write_text("# demo\nuser line\n", encoding="utf-8")     # kullanıcı bu arada commit attı
    git(repo, "commit", "-q", "-am", "user edit")
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 7
    assert "conflicts with work already integrated (README.md)" in capsys.readouterr().out
    assert TaskStore(repo).load().get("T-0001").state != "completed"
    assert run("task", "sync", "T-0001", "--project-dir", repo) == 7
    assert "CONFLICTS in: README.md" in capsys.readouterr().out
    (ws(repo) / "README.md").write_text("# demo\nuser line\nagent line\n", encoding="utf-8")   # ajan çözdü
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert git(repo, "show", "agentnexus/integration:README.md") == "# demo\nuser line\nagent line"


def test_passing_evidence_is_reused_only_while_the_content_is_unchanged(repo, capsys):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("v1\n", encoding="utf-8")
    assert run("task", "verify", "T-0001", "--project-dir", repo) == 0
    task = TaskStore(repo).load().get("T-0001")
    assert task.evidence[-1]["commit"] and task.evidence[-1]["fingerprint"] == \
        git(ws(repo), "rev-parse", "HEAD^{tree}")
    (ws(repo) / "feature.txt").write_text("v2 — changed after the test\n", encoding="utf-8")
    capsys.readouterr()
    assert run("task", "complete", "T-0001", "--project-dir", repo) == 3       # `complete` yeniden test koşturmaz
    assert "changed after the last passing test run" in capsys.readouterr().out
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0         # `finish` koşturur
    assert "passed" in capsys.readouterr().out
    assert len([e for e in TaskStore(repo).load().get("T-0001").evidence if e["kind"] == "test"]) == 2


def test_finish_does_not_rerun_tests_for_unchanged_content(repo, capsys):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("v1\n", encoding="utf-8")
    run("task", "verify", "T-0001", "--project-dir", repo)
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert "still valid (content unchanged)" in capsys.readouterr().out
    assert len([e for e in TaskStore(repo).load().get("T-0001").evidence if e["kind"] == "test"]) == 1


def test_test_caches_are_neither_committed_nor_counted_as_changes(repo, capsys):
    (repo / "make_cache").write_text("", encoding="utf-8")
    git(repo, "add", "make_cache")
    git(repo, "commit", "-q", "-m", "tests leave a cache behind")
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("v1\n", encoding="utf-8")
    assert run("task", "verify", "T-0001", "--project-dir", repo) == 0
    assert (ws(repo) / "__pycache__" / "x.pyc").is_file()
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert "still valid" in capsys.readouterr().out
    assert "__pycache__" not in git(repo, "ls-tree", "-r", "--name-only", "agentnexus/integration")
    assert not ws(repo).exists()            # yalnız önbellek kalmıştı: worktree yine de kaldırıldı


def test_a_workspace_with_uncommitted_task_content_is_never_removed(repo):
    set_config(repo, workspace={"cleanup": "manual"})
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    run("task", "finish", "T-0001", "--project-dir", repo)
    (ws(repo) / "later.txt").write_text("written after completion\n", encoding="utf-8")
    assert workspace.remove_workspace(repo, ws(repo)) is False
    assert run("workspace", "prune", "--project-dir", repo) == 0
    assert (ws(repo) / "later.txt").read_text(encoding="utf-8") == "written after completion\n"


def test_dependent_task_starts_from_the_integrated_result(repo, capsys):
    add(repo, "a", "a.txt")
    add(repo, "uses a", "b.txt", extra=("--depends", "T-0001"))
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo, "T-0001") / "a.txt").write_text("a\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert run("task", "begin", "T-0002", "--project-dir", repo) == 0
    assert (ws(repo, "T-0002") / "a.txt").read_text(encoding="utf-8") == "a\n"   # henüz kullanıcının dalında değil


def test_shared_mode_task_is_refused_while_integrated_work_is_unapplied(repo, capsys):
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")                 # bu görev ortak ağaca düşerdi
    add(repo, "edit readme", "README.md")
    capsys.readouterr()
    assert run("task", "begin", "T-0002", "--project-dir", repo) == 1
    assert "not applied to your branch yet" in capsys.readouterr().out
    assert TaskStore(repo).load().get("T-0002").state == "pending"


def test_interrupted_task_keeps_its_uncommitted_work_for_the_next_session(repo, monkeypatch):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("half done\n", encoding="utf-8")
    assert run("task", "recover", "--apply", "--ids", "T-0001", "--force", "--project-dir", repo) == 0
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s2")
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    assert (ws(repo) / "feature.txt").read_text(encoding="utf-8") == "half done\n"
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0


def test_reopened_task_restarts_from_the_integrated_state(repo):
    add(repo, "add feature", "feature.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("v1\n", encoding="utf-8")
    run("task", "finish", "T-0001", "--project-dir", repo)
    add(repo, "other", "other.txt")
    run("task", "begin", "T-0002", "--project-dir", repo)
    (ws(repo, "T-0002") / "other.txt").write_text("o\n", encoding="utf-8")
    run("task", "finish", "T-0002", "--project-dir", repo)
    assert run("task", "reopen", "T-0001", "--reason", "needs a change", "--project-dir", repo) == 0
    assert run("task", "begin", "T-0001", "--project-dir", repo) == 0
    assert (ws(repo) / "other.txt").is_file() and (ws(repo) / "feature.txt").read_text("utf-8") == "v1\n"
    (ws(repo) / "feature.txt").write_text("v2\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    assert git(repo, "show", "agentnexus/integration:feature.txt") == "v2"


def test_workspace_list_and_prune(repo, capsys):
    set_config(repo, workspace={"cleanup": "manual"})
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    run("task", "finish", "T-0001", "--project-dir", repo)
    assert ws(repo).is_dir()                                                    # cleanup=manual: yerinde
    code, data = out_json(capsys, "workspace", "list", "--project-dir", repo)
    assert data["workspaces"][0]["task"] == "T-0001" and data["workspaces"][0]["exists"] is True
    assert run("workspace", "prune", "--project-dir", repo) == 0
    assert "removed 1 clean workspace(s): T-0001" in capsys.readouterr().out and not ws(repo).exists()


# --- kırmızı → yeşil ---------------------------------------------------------------

def test_fix_records_a_failing_baseline_and_completes_after_the_fix(repo, capsys):
    (repo / "required.txt").write_text("feature.txt\n", encoding="utf-8")       # testler şu an başarısız
    git(repo, "add", "required.txt")
    git(repo, "commit", "-q", "-m", "failing requirement")
    add(repo, "fix missing feature", "feature.txt", extra=("--kind", "fix"))
    code, data = out_json(capsys, "task", "begin", "T-0001", "--project-dir", repo)
    assert data["started"][0]["baseline"]["exit_code"] == 1
    assert "failing run is already recorded" in (repo / ".agentnexus" / "packets" / "T-0001.md").read_text("utf-8")
    task = TaskStore(repo).load().get("T-0001")
    assert task.state == "running" and task.evidence[0]["kind"] == "baseline" and not task.attempts
    (ws(repo) / "feature.txt").write_text("fixed\n", encoding="utf-8")
    code, data = out_json(capsys, "task", "finish", "T-0001", "--project-dir", repo)
    gate = next(g for g in data["results"][0]["gates"] if g["gate"] == "reproduction")
    assert code == 0 and gate["status"] == "pass" and "failed before the fix" in gate["detail"]


def test_fix_without_a_failing_run_cannot_complete_until_one_exists_or_is_waived(repo, capsys):
    add(repo, "fix something", "feature.txt", extra=("--kind", "fix"))
    code, data = out_json(capsys, "task", "begin", "T-0001", "--project-dir", repo)
    assert data["started"][0]["baseline"]["exit_code"] == 0                      # mevcut testler geçiyor
    assert "FIRST add a test that fails" in (repo / ".agentnexus" / "packets" / "T-0001.md").read_text("utf-8")
    (ws(repo) / "feature.txt").write_text("fixed\n", encoding="utf-8")
    code, data = out_json(capsys, "task", "finish", "T-0001", "--project-dir", repo)
    gate = next(g for g in data["results"][0]["gates"] if g["gate"] == "reproduction")
    assert code == 3 and gate["status"] == "fail" and "without a recorded failing run" in gate["detail"]
    assert run("task", "waive", "T-0001", "--reproduction", "--reason", "timing bug, not testable",
               "--project-dir", repo) == 0
    code, data = out_json(capsys, "task", "finish", "T-0001", "--project-dir", repo)
    gate = next(g for g in data["results"][0]["gates"] if g["gate"] == "reproduction")
    assert code == 0 and gate["status"] == "warn" and "timing bug" in gate["detail"]


def test_regression_test_added_first_then_fixed_is_red_then_green(repo, capsys):
    add(repo, "fix something", "feature.txt", "required.txt", extra=("--kind", "fix"))
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "required.txt").write_text("feature.txt\n", encoding="utf-8")   # önce başarısız test
    assert run("task", "verify", "T-0001", "--project-dir", repo) == 5
    (ws(repo) / "feature.txt").write_text("fixed\n", encoding="utf-8")          # sonra düzeltme
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0


def test_a_critical_fix_cannot_waive_the_failing_run(repo, capsys):
    add(repo, "fix something", "feature.txt", extra=("--kind", "fix", "--priority", "critical"))
    run("task", "begin", "T-0001", "--project-dir", repo)
    run("task", "waive", "T-0001", "--reproduction", "--reason", "trust me", "--project-dir", repo)
    code, data = out_json(capsys, "task", "gates", "T-0001", "--project-dir", repo)
    gate = next(g for g in data["gates"] if g["gate"] == "reproduction")
    assert gate["status"] == "fail" and "critical fix cannot waive" in gate["detail"]


def test_debugger_tasks_are_fixes_by_default(repo):
    run("task", "add", "fix it", "--agent", "debugger", "--files", "x.py", "--project-dir", repo)
    run("task", "add", "build it", "--agent", "developer", "--files", "y.py", "--project-dir", repo)
    tasks = TaskStore(repo).load().tasks
    assert tasks["T-0001"].kind == "fix" and tasks["T-0002"].kind == "change"


# --- test bütünlüğü -----------------------------------------------------------------

def test_changing_an_existing_test_file_requires_independent_review(repo, capsys, monkeypatch, isolated_home):
    from test_approvals import SESSION, write_review_report
    monkeypatch.setenv("AGENTNEXUS_SESSION", SESSION)
    (repo / "test_feature.py").write_text("assert True\n", encoding="utf-8")
    git(repo, "add", "test_feature.py")
    git(repo, "commit", "-q", "-m", "a test")
    add(repo, "refactor", "feature.txt", "test_feature.py")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("x\n", encoding="utf-8")
    (ws(repo) / "test_feature.py").write_text("# assertion removed\n", encoding="utf-8")
    code, data = out_json(capsys, "task", "finish", "T-0001", "--project-dir", repo)
    review = next(g for g in data["results"][0]["gates"] if g["gate"] == "review")
    assert code == 3 and "existing test file(s) were changed (test_feature.py)" in review["detail"]
    assert run("task", "review", "T-0001", "--reviewer", "nexus-reviewer", "--verdict", "approve", "--summary",
               "test change is justified", "--project-dir", repo) == 0
    write_review_report(isolated_home, repo)
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0


def test_adding_a_new_test_file_does_not_force_a_review(repo):
    add(repo, "feature with test", "feature.txt", "test_new.py")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "feature.txt").write_text("x\n", encoding="utf-8")
    (ws(repo) / "test_new.py").write_text("assert True\n", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0


# --- küçük kurallar -------------------------------------------------------------------

def test_depends_without_arguments_no_longer_clears_dependencies(repo, capsys):
    add(repo, "a", "a.txt")
    add(repo, "b", "b.txt", extra=("--depends", "T-0001"))
    assert run("task", "depends", "T-0002", "--project-dir", repo) == 1
    assert "--clear" in capsys.readouterr().err
    assert TaskStore(repo).load().get("T-0002").depends_on == ["T-0001"]
    assert run("task", "depends", "T-0002", "--clear", "--project-dir", repo) == 0
    assert TaskStore(repo).load().get("T-0002").depends_on == []


def test_unsupported_repositories_are_named(repo):
    assert workspace.unsupported_reason(repo) is None
    (repo / ".gitmodules").write_text("", encoding="utf-8")
    assert workspace.unsupported_reason(repo) == "repositories with submodules are not supported"
    (repo / ".gitmodules").unlink()
    git(repo, "checkout", "-q", "--detach")
    assert workspace.unsupported_reason(repo) == "the repository is in detached-HEAD state"


def test_brief_is_one_compact_snapshot(repo, capsys):
    add(repo, "a", "a.txt")
    add(repo, "b", "b.txt", extra=("--depends", "T-0001"))
    code, data = out_json(capsys, "brief", "--project-dir", repo)
    assert code == 0 and data["workspace"]["mode"] == "worktree" and data["test_command"][-1] == "check.py"
    assert [t["id"] for t in data["ready"]] == ["T-0001"] and data["counts"] == {"pending": 2}
    assert run("brief", "--project-dir", repo) == 0
    text = capsys.readouterr().out
    assert "one git worktree per task" in text and "ready now (conflict-free batch)" in text
    assert len(text.splitlines()) <= 8


def test_brief_says_when_the_project_is_not_initialised(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert run("brief", "--project-dir", plain) == 1
    assert "not initialised" in capsys.readouterr().out


# --- bağımsız güvenlik incelemesinin bulguları (regresyon) ------------------------------

@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_swapped_integration_directory_never_resets_the_users_checkout(repo, capsys):
    """YÜKSEK: `_integration` dizini ana kopyayı gösteren bir sembolik bağla değiştirilirse
    `reset --hard` + `clean` kullanıcının commit'lenmemiş işini siliyordu."""
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    (repo / "README.md").write_text("# demo\nunsaved user work\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("mine\n", encoding="utf-8")
    integration = repo / ".agentnexus" / "worktrees" / "_integration"
    os.replace(integration, repo / ".agentnexus" / "worktrees" / "moved-away")
    os.symlink(repo, integration, target_is_directory=True)
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 1
    assert "symbolic link" in capsys.readouterr().out
    assert (repo / "README.md").read_text(encoding="utf-8") == "# demo\nunsaved user work\n"
    assert (repo / "untracked.txt").read_text(encoding="utf-8") == "mine\n"
    add(repo, "b", "b.txt")
    assert run("task", "begin", "T-0002", "--project-dir", repo) == 1         # yeni görev de başlamaz
    assert (repo / "untracked.txt").is_file()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_swapped_task_workspace_never_commits_in_the_users_checkout(repo, capsys):
    """Görev worktree'si ana kopyaya bağlanırsa "checkpoint" kullanıcının dalına commit atmamalı."""
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    os.replace(ws(repo), repo / ".agentnexus" / "worktrees" / "elsewhere")
    os.symlink(repo, ws(repo), target_is_directory=True)
    (repo / "README.md").write_text("# demo\nunsaved\n", encoding="utf-8")
    head = git(repo, "rev-parse", "main")
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 1
    assert git(repo, "rev-parse", "main") == head                              # kullanıcının dalına commit atılmadı
    assert "M README.md" in git(repo, "status", "--porcelain")                 # değişikliği hâlâ commit'lenmemiş


def test_verify_worktree_accepts_only_real_agentnexus_worktrees(repo):
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    workspace.verify_worktree(repo, ws(repo), "agentnexus/T-0001")
    with pytest.raises(workspace.WorkspaceError, match="expected 'agentnexus/other'"):
        workspace.verify_worktree(repo, ws(repo), "agentnexus/other")
    with pytest.raises(workspace.WorkspaceError, match="not an AgentNexus worktree directory"):
        workspace.verify_worktree(repo, repo, None)
    plain = repo / ".agentnexus" / "worktrees" / "plain"
    plain.mkdir()
    with pytest.raises(workspace.WorkspaceError, match="not the top level of its own git worktree"):
        workspace.verify_worktree(repo, plain, None)


def test_evidence_does_not_cover_content_that_appeared_during_the_test_run(repo, capsys):
    """ORTA: kanıt, koşu bittikten sonraki içeriğe bağlanıyordu; koşu sırasında oluşan içerik
    test edilmemiş olduğu hâlde "geçti" sayılabiliyordu."""
    (repo / "check.py").write_text("open('written_by_the_test.txt', 'w').write('x')\n" + CHECK, encoding="utf-8")
    git(repo, "commit", "-q", "-am", "the test run leaves a file behind")
    add(repo, "a", "a.txt", "written_by_the_test.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    assert run("task", "verify", "T-0001", "--project-dir", repo) == 0
    entry = TaskStore(repo).load().get("T-0001").evidence[-1]
    assert entry["fingerprint"].startswith("changed-during-test:")            # o içerikte test edilmedi
    capsys.readouterr()
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0        # commit edilip yeniden test edilir
    assert "passed" in capsys.readouterr().out
    tests = [e for e in TaskStore(repo).load().get("T-0001").evidence if e["kind"] == "test"]
    assert len(tests) == 2 and tests[-1]["fingerprint"] == git(repo, "rev-parse", "agentnexus/T-0001^{tree}")


def test_integration_is_undone_when_completion_fails_for_any_reason(repo, monkeypatch, capsys):
    """DÜŞÜK: kapı dışı bir hatada (kilit, sahiplik…) birleştirme commit'i dalda kalıyordu."""
    from agentnexus.tasks import Board, TaskError
    add(repo, "a", "a.txt")
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "a.txt").write_text("a\n", encoding="utf-8")
    tip = git(repo, "rev-parse", "agentnexus/integration")

    def boom(self, *args, **kwargs):
        raise TaskError("simulated failure while completing")

    original = Board.record_note
    monkeypatch.setattr(Board, "record_note", boom)
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 1
    assert git(repo, "rev-parse", "agentnexus/integration") == tip
    assert TaskStore(repo).load().get("T-0001").state != "completed"
    monkeypatch.setattr(Board, "record_note", original)
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0


def test_passing_post_merge_test_that_changes_content_is_not_applied(repo):
    script = ("from pathlib import Path\n"
              "if Path('a.txt').exists() and Path('b.txt').exists():\n"
              "    Path('a.txt').write_text('not the tested value', encoding='utf-8')\n"
              "print('ok')\n")
    (repo / "check.py").write_text(script, encoding="utf-8")
    git(repo, "commit", "-q", "-am", "post-merge content change fixture")
    add(repo, "a", "a.txt")
    add(repo, "b", "b.txt")
    assert run("task", "begin", "T-0001", "T-0002", "--project-dir", repo) == 0
    (ws(repo, "T-0001") / "a.txt").write_text("a", encoding="utf-8")
    (ws(repo, "T-0002") / "b.txt").write_text("b", encoding="utf-8")
    assert run("task", "finish", "T-0001", "--project-dir", repo) == 0
    previous = git(repo, "rev-parse", "agentnexus/integration")
    assert run("task", "finish", "T-0002", "--project-dir", repo) != 0
    assert git(repo, "rev-parse", "agentnexus/integration") == previous
    assert TaskStore(repo).load().get("T-0002").state != "completed"
    assert git(repo, "show", "agentnexus/integration:a.txt") == "a"
    assert not (repo / "a.txt").exists() and not (repo / "b.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_workspace_flow_does_not_need_to_write_git_config(repo):
    """Önerilen sandbox profili `.git/config` yazımını kapatır; akış buna ihtiyaç duymamalı."""
    config = repo / ".git" / "config"
    config.chmod(0o444)
    try:
        add(repo, "a", "a.txt")
        add(repo, "b", "b.txt")
        assert run("task", "begin", "--project-dir", repo) == 0
        (ws(repo, "T-0001") / "a.txt").write_text("a\n", encoding="utf-8")
        (ws(repo, "T-0002") / "b.txt").write_text("b\n", encoding="utf-8")
        assert run("task", "finish", "T-0001", "T-0002", "--project-dir", repo) == 0
        assert run("integrate", "--apply", "--project-dir", repo) == 0
        assert (repo / "a.txt").is_file() and (repo / "b.txt").is_file()
    finally:
        config.chmod(0o644)


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX permissions")
def test_session_that_cannot_write_git_worktrees_falls_back_and_says_why(repo, capsys):
    """Canlı ölçüm: Claude Code'un sandbox'ı `.git/worktrees` yazımını engeller. Görev başlamamış
    kalmak yerine proje dizininde çalışır ve nedeni kaydedilir; zorlanmış worktree kipi ise hata verir."""
    blocked = repo / ".git" / "worktrees"
    blocked.mkdir(exist_ok=True)
    blocked.chmod(0o500)
    try:
        assert "cannot create git worktrees" in workspace.worktree_write_blocked(repo)
        add(repo, "a", "a.txt")
        code, data = out_json(capsys, "task", "begin", "T-0001", "--project-dir", repo)
        info = data["started"][0]["workspace"]
        assert code == 0 and info["mode"] == "shared" and "cannot create git worktrees" in info["reason"]
        assert run("brief", "--project-dir", repo) == 0
        assert "shared project directory (this session cannot create git worktrees" in capsys.readouterr().out
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        assert run("task", "finish", "T-0001", "--project-dir", repo) == 0      # v0.2.x davranışıyla tamamlanır
        set_config(repo, workspace={"mode": "worktree"})
        add(repo, "b", "b.txt")
        assert run("task", "begin", "T-0002", "--project-dir", repo) == 1
        assert "workspace.mode is 'worktree' but this session cannot create git worktrees" in capsys.readouterr().out
    finally:
        blocked.chmod(0o700)
    assert workspace.worktree_write_blocked(repo) is None
    assert not list((repo / ".git" / "worktrees").glob(".agentnexus-probe-*"))   # deneme iz bırakmaz
