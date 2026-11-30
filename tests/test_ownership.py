"""Ajan sahipliği, çalışma alanı hook'ları, oturum koruyucusu ve şablon ayarları."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from agentnexus import state
from agentnexus.cli import main
from agentnexus.cli_runtime import guards_observed, mark_guard
from agentnexus.memory import init_project
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import AGENTS, ClaudeCodeAdapter
from agentnexus.tasks import Board, OwnershipError, TaskError, TaskStore

from conftest import parse_frontmatter, state_file

PY = sys.executable
HAS_GIT = shutil.which("git") is not None
needs_git = pytest.mark.skipif(not HAS_GIT, reason="git is required")
ADAPTER = ClaudeCodeAdapter()
ASSETS = {a.relpath: a.content for a in ADAPTER.render_assets(resolve_models("balanced"))}
USER = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.invalid",
        "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.invalid"}


def at(minute: int = 0) -> datetime:
    return datetime(2026, 11, 27, 12, minute, tzinfo=timezone.utc)


def run(*argv) -> int:
    return main([str(a) for a in argv])


def git(cwd, *args) -> str:
    out = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", env={**os.environ, **USER})
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def hook(kind: list[str], payload: dict, cwd) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-m", "agentnexus", "hook", *kind], input=json.dumps(payload).encode(),
                          cwd=cwd, capture_output=True)


def rewritten(out: subprocess.CompletedProcess) -> dict | None:
    text = out.stdout.decode().strip()
    return json.loads(text)["hookSpecificOutput"] if text else None


# --- sahiplik kuralı (çekirdek) -------------------------------------------------

def board_with_running() -> Board:
    b = Board()
    b.add("a", now=at(), agent="developer", files=["a.py"])
    b.start("T-0001", session="s", now=at(1))
    return b


def test_one_writer_per_task_per_round():
    b = board_with_running()
    task, new = b.claim("T-0001", agent_id="agent-A", agent_type="nexus-developer", session="s", now=at(2))
    assert new and task.claim["agent_id"] == "agent-A" and task.claim["epoch"] == task.epoch
    assert b.claim("T-0001", agent_id="agent-A", agent_type="nexus-developer", session="s", now=at(3))[1] is False
    with pytest.raises(OwnershipError, match="another agent instance"):
        b.claim("T-0001", agent_id="agent-B", agent_type="nexus-developer", session="s", now=at(4))
    assert [t.id for t in b.claimed_by("agent-A")] == ["T-0001"] and b.claimed_by("agent-B") == []


def test_a_new_round_releases_the_claim():
    b = board_with_running()
    b.claim("T-0001", agent_id="agent-A", agent_type="nexus-developer", session="s", now=at(2))
    b.attempt("T-0001", agent="debugger", note="hypothesis", max_attempts=3, session="s", now=at(3))
    assert b.current_claim(b.get("T-0001")) is None                       # düzeltme turu: yeni ajan üstlenebilir
    task, new = b.claim("T-0001", agent_id="agent-B", agent_type="nexus-debugger", session="s", now=at(4))
    assert new and task.claim["agent_type"] == "nexus-debugger"


def test_recovery_releases_the_claim_and_other_sessions_cannot_claim():
    b = board_with_running()
    with pytest.raises(OwnershipError):
        b.claim("T-0001", agent_id="x", agent_type="nexus-developer", session="other-session", now=at(2))
    b.claim("T-0001", agent_id="agent-A", agent_type="nexus-developer", session="s", now=at(2))
    b.recover(["T-0001"], session="s2", now=at(3))
    assert b.get("T-0001").claim is None
    with pytest.raises(TaskError, match="only an active task"):
        b.claim("T-0001", agent_id="agent-A", agent_type="nexus-developer", session="s", now=at(4))


# --- hook'lar: çalışma alanı ve örtük sahiplik ------------------------------------

@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    p = tmp_path / "repo"
    (p / "src").mkdir(parents=True)
    git(p, "init", "-q", "-b", "main")
    (p / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (p / ".gitignore").write_text(".agentnexus/\n", encoding="utf-8")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "base")
    assert run("init", "--project-dir", p) == 0
    return p


def start(repo, *titles_files):
    for title, files in titles_files:
        assert run("task", "add", title, "--agent", "developer", "--files", files, "--project-dir", repo) == 0
    assert run("task", "begin", "--project-dir", repo) == 0


def ws(repo, task_id="T-0001"):
    return repo / ".agentnexus" / "worktrees" / task_id


def payload(repo, agent="a1", agent_type="nexus-developer", **tool_input):
    data = {"cwd": str(repo), "session_id": "s1", "tool_input": tool_input}
    if agent:
        data.update({"agent_id": agent, "agent_type": agent_type})
    return data


@needs_git
def test_write_in_the_workspace_claims_the_task_and_blocks_a_second_agent(repo):
    start(repo, ("a", "src"))
    target = str(ws(repo) / "src" / "app.py")
    assert hook(["guard-write"], payload(repo, file_path=target), repo).returncode == 0
    claim = TaskStore(repo).load().get("T-0001").claim
    assert claim["agent_id"] == "a1" and claim["agent_type"] == "nexus-developer"
    second = hook(["guard-write"], payload(repo, agent="b2", file_path=target), repo)
    assert second.returncode == 2 and b"another agent instance" in second.stderr
    assert hook(["guard-write"], payload(repo, file_path=target), repo).returncode == 0   # sahibi yazmaya devam eder


@needs_git
def test_writes_to_the_main_checkout_are_redirected_by_message(repo):
    start(repo, ("a", "src"))
    hook(["guard-write"], payload(repo, file_path=str(ws(repo) / "src" / "app.py")), repo)   # üstlen
    out = hook(["guard-write"], payload(repo, file_path="src/app.py"), repo)
    assert out.returncode == 2
    assert b"works in its own workspace" in out.stderr and str(ws(repo) / "src" / "app.py").encode() in out.stderr


@needs_git
def test_scope_and_protected_paths_apply_inside_the_workspace(repo):
    start(repo, ("a", "src"))
    inside = lambda rel: hook(["guard-write"], payload(repo, file_path=str(ws(repo) / rel)), repo)  # noqa: E731
    assert inside("src/new.py").returncode == 0
    out = inside("docs/readme.md")
    assert out.returncode == 2 and b"outside the declared file scope" in out.stderr
    assert inside(".claude/settings.json").returncode == 2
    assert inside(".agentnexus/memory/notes.md").returncode == 2          # bellek notları ana projededir
    integration = hook(["guard-write"], payload(repo, file_path=str(ws(repo, "_integration") / "src" / "x.py")), repo)
    assert integration.returncode == 2 and b"integration checkout" in integration.stderr
    note = hook(["guard-write"], payload(repo, file_path=".agentnexus/memory/progress.md"), repo)
    assert note.returncode == 0


@needs_git
def test_bash_runs_in_the_claimed_workspace_without_auto_approval(repo):
    start(repo, ("a", "src"))
    out = hook(["guard-bash", "writer"], payload(repo, command="python3 -m pytest -q"), repo)
    spec = rewritten(out)
    assert out.returncode == 0 and spec["updatedInput"]["command"].endswith("&& python3 -m pytest -q")
    assert str(ws(repo)) in spec["updatedInput"]["command"]
    assert "permissionDecision" not in spec                                 # kullanıcının izin akışı değişmez
    assert TaskStore(repo).load().get("T-0001").claim["agent_id"] == "a1"   # tek aday görev: örtük sahiplik
    already = hook(["guard-bash", "writer"], payload(repo, command=f"cd '{ws(repo)}' && ls"), repo)
    assert already.returncode == 0 and rewritten(already) is None
    cli = hook(["guard-bash", "writer"], payload(repo, command="agentnexus task verify T-0001"), repo)
    spec = rewritten(cli)                       # CLI çağrısı: dizin değişmez, yalnız ajan kimliği aktarılır
    assert cli.returncode == 0 and spec["updatedInput"]["command"] == \
        "export AGENTNEXUS_AGENT_ID=a1 AGENTNEXUS_AGENT_TYPE=nexus-developer; agentnexus task verify T-0001"
    assert "permissionDecision" not in spec


@needs_git
def test_two_parallel_tasks_of_one_role_are_told_apart_by_the_first_path(repo):
    start(repo, ("a", "src/a.py"), ("b", "src/b.py"))
    ambiguous = hook(["guard-bash", "writer"], payload(repo, command="ls"), repo)
    assert ambiguous.returncode == 0 and rewritten(ambiguous) is None       # hangi görev olduğu henüz belli değil
    assert hook(["guard-write"], payload(repo, agent="a1", file_path=str(ws(repo, "T-0002") / "src" / "b.py")),
                repo).returncode == 0
    assert hook(["guard-write"], payload(repo, agent="b2", file_path=str(ws(repo, "T-0001") / "src" / "a.py")),
                repo).returncode == 0
    tasks = TaskStore(repo).load().tasks
    assert tasks["T-0002"].claim["agent_id"] == "a1" and tasks["T-0001"].claim["agent_id"] == "b2"
    crossed = hook(["guard-write"], payload(repo, agent="a1", file_path=str(ws(repo, "T-0001") / "src" / "a.py")), repo)
    assert crossed.returncode == 2 and b"stay in your own task workspace" in crossed.stderr
    mine = rewritten(hook(["guard-bash", "writer"], payload(repo, agent="a1", command="ls"), repo))
    assert str(ws(repo, "T-0002")) in mine["updatedInput"]["command"]


@needs_git
def test_branch_switching_and_identity_spoofing_are_refused_in_a_workspace(repo):
    start(repo, ("a", "src"))
    for command in ("git checkout main", "git switch -c other", "git worktree add ../x"):
        out = hook(["guard-bash", "writer"], payload(repo, command=command), repo)
        assert out.returncode == 2 and b"do not switch branches" in out.stderr, command
    spoof = hook(["guard-bash", "writer"],
                 payload(repo, command="AGENTNEXUS_AGENT_ID=other agentnexus task verify T-0001"), repo)
    assert spoof.returncode == 2 and b"identity" in spoof.stderr


@needs_git
def test_reads_are_pointed_at_the_workspace_and_never_blocked(repo):
    start(repo, ("a", "src"))
    hook(["guard-write"], payload(repo, file_path=str(ws(repo) / "src" / "app.py")), repo)
    read = rewritten(hook(["guard-read"], {**payload(repo, file_path=str(repo / "src" / "app.py")),
                                           "tool_name": "Read"}, repo))
    assert read["updatedInput"]["file_path"] == str(ws(repo) / "src" / "app.py")
    grep = rewritten(hook(["guard-read"], {**payload(repo, pattern="VALUE"), "tool_name": "Grep"}, repo))
    assert grep["updatedInput"] == {"pattern": "VALUE", "path": str(ws(repo))}
    packet = hook(["guard-read"], {**payload(repo, file_path=str(repo / ".agentnexus" / "packets" / "T-0001.md")),
                                   "tool_name": "Read"}, repo)
    assert packet.returncode == 0 and rewritten(packet) is None            # paketler yerinde okunur
    stranger = hook(["guard-read"], {**payload(repo, agent="zz", agent_type="nexus-reviewer",
                                               file_path=str(repo / "src" / "app.py")), "tool_name": "Read"}, repo)
    assert stranger.returncode == 0 and rewritten(stranger) is None
    broken = subprocess.run([PY, "-m", "agentnexus", "hook", "guard-read"], input=b"{not json", cwd=repo,
                            capture_output=True)
    assert broken.returncode == 0                                           # okuma yönlendirmesi asla engellemez


def test_shared_tree_scope_is_the_agents_own_task_not_the_union(project, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    init_project(project)
    for title, files in (("a", "src/a.py"), ("b", "src/b.py")):
        run("task", "add", title, "--agent", "developer", "--files", files, "--project-dir", project)
    assert run("task", "begin", "--project-dir", project) == 0              # git yok: ortak ağaç
    base = {"cwd": str(project), "session_id": "s1", "agent_type": "nexus-developer"}
    first = hook(["guard-write"], {**base, "agent_id": "a1", "tool_input": {"file_path": "src/a.py"}}, project)
    assert first.returncode == 0                                            # iki aday var: yol henüz bağlamaz
    tasks = TaskStore(project).load().tasks
    assert tasks["T-0001"].claim is None and tasks["T-0002"].claim is None


# --- orkestratör ve ana oturum ----------------------------------------------------

def test_orchestrator_commands_carry_the_callers_identity_and_are_auto_allowed(project):
    init_project(project)
    data = {"cwd": str(project), "session_id": "s1", "agent_id": "orch-1", "agent_type": "nexus-orchestrator",
            "tool_input": {"command": "agentnexus task list --json; agentnexus brief", "description": "x"}}
    out = hook(["guard-bash", "orchestrator"], data, project)
    spec = rewritten(out)
    assert out.returncode == 0 and spec["permissionDecision"] == "allow"
    assert spec["updatedInput"]["command"] == ("export AGENTNEXUS_AGENT_ID=orch-1 AGENTNEXUS_AGENT_TYPE="
                                               "nexus-orchestrator; agentnexus task list --json; agentnexus brief")
    assert spec["updatedInput"]["description"] == "x"                       # diğer alanlar korunur
    plain = hook(["guard-bash", "orchestrator"], {**data, "tool_input": {"command": "ls"}}, project)
    assert plain.returncode == 0 and rewritten(plain) is None
    # Başka bir komut içeren çağrı otomatik onaylanmaz: dosya okuma iznini kullanıcı verir.
    mixed = rewritten(hook(["guard-bash", "orchestrator"],
                           {**data, "tool_input": {"command": "agentnexus brief; cat ../other/secrets.txt"}}, project))
    assert mixed["updatedInput"]["command"].endswith("agentnexus brief; cat ../other/secrets.txt")
    assert "permissionDecision" not in mixed
    echoed = rewritten(hook(["guard-bash", "orchestrator"],
                            {**data, "tool_input": {"command": 'agentnexus task finish T-0001; echo "exit=$?"'}},
                            project))
    assert echoed["permissionDecision"] == "allow"
    for denied in ("agentnexus integrate --apply", "agentnexus state location project",
                   "agentnexus config set integration.apply auto", "agentnexus workspace prune"):
        out = hook(["guard-bash", "orchestrator"], {**data, "tool_input": {"command": denied}}, project)
        assert out.returncode == 2 and rewritten(out) is None, denied
    for allowed in ("agentnexus task begin", "agentnexus task finish T-0001 T-0002", "agentnexus integrate",
                    "agentnexus task waive T-0001 --reproduction --reason x", "agentnexus state check"):
        assert hook(["guard-bash", "orchestrator"], {**data, "tool_input": {"command": allowed}},
                    project).returncode == 0, allowed


def test_journal_names_the_agent_that_ran_the_command(project, monkeypatch):
    init_project(project)
    monkeypatch.setenv("AGENTNEXUS_AGENT_ID", "orch-1")
    monkeypatch.setenv("AGENTNEXUS_AGENT_TYPE", "nexus-orchestrator")
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    run("task", "add", "a", "--project-dir", project)
    record = state.read_journal(TaskStore(project).journal_path)[0][-1]
    assert record["actor"] == {"session": "s1", "agent_id": "orch-1", "agent_type": "nexus-orchestrator"}
    assert record["op"] == "task add"


def test_session_guard_protects_agentnexus_but_not_the_users_own_requests(project):
    init_project(project)
    base = {"cwd": str(project), "session_id": "s1"}
    session = lambda command: hook(["guard-bash", "session"], {**base, "tool_input": {"command": command}}, project)  # noqa: E731
    for denied in ("agentnexus task approve T-0001", "agentnexus approval set-passphrase",
                   "agentnexus state location project", f"echo x > {state.state_dir(project)}/tasks.json",
                   "AGENTNEXUS_AGENT_ID=x agentnexus task list"):
        assert session(denied).returncode == 2, denied
    for allowed in ("git push origin main", "agentnexus config test-command -- pytest -q", "rm -rf build",
                    "agentnexus integrate --apply", "agentnexus init --git", "cat .agentnexus/config.json"):
        assert session(allowed).returncode == 0, allowed


def test_a_session_hook_alone_does_not_count_as_agent_guards(project):
    init_project(project)
    since = "2026-01-01T00:00:00+00:00"
    mark_guard(project, "s1", "bash-session", None)
    assert guards_observed(project, "s1", since) is False                  # yalnız ana oturum becerisinin hook'u
    mark_guard(project, "s1", "write", "nexus-developer", {"level": "medium"})
    assert guards_observed(project, "s1", since) is True
    entry = json.loads(state_file(project, "guard-state.json").read_text(encoding="utf-8"))["sessions"]["s1"]
    assert entry["effort"] == {"nexus-developer": "medium"} and "write:nexus-developer" in entry["labels"]


# --- şablonlar ---------------------------------------------------------------------

def test_orchestrator_has_only_the_tools_it_needs_and_a_pinned_effort():
    front = parse_frontmatter(ASSETS["agents/nexus-orchestrator.md"])
    assert front["tools"] == "Agent, Bash" and front["effort"] == "medium" and front["model"] == "fable"
    assert parse_frontmatter(ASSETS["agents/nexus-documentation.md"])["effort"] == "low"
    assert "effort" not in parse_frontmatter(ASSETS["agents/nexus-developer.md"])   # oturumunkini devralır
    data = ADAPTER.agents_json(resolve_models("balanced"))
    assert data["nexus-orchestrator"]["effort"] == "medium" and "effort" not in data["nexus-developer"]


def test_writer_agents_have_read_write_and_bash_guards():
    for spec in AGENTS:
        text = ASSETS[f"agents/nexus-{spec.role}.md"]
        writes = "Write" in spec.tools
        assert ("agentnexus hook guard-write" in text) == writes, spec.role
        assert ("agentnexus hook guard-read" in text) == writes, spec.role
        if "Bash" in spec.tools and spec.role != "orchestrator":
            assert "agentnexus hook guard-bash writer" in text


def test_main_session_skills_carry_the_session_guard():
    for name in ("nexus", "nexus-brain", "nexus-dev", "nexus-fix", "nexus-continue", "nexus-plan", "nexus-test",
                 "nexus-audit", "nexus-init", "nexus-scan"):
        text = ASSETS[f"skills/{name}/SKILL.md"].split("\n---\n", 1)[0]
        assert "agentnexus hook guard-bash session" in text and "agentnexus hook guard-write" in text, name
    status = ASSETS["skills/nexus-status/SKILL.md"].split("\n---\n", 1)[0]
    assert "hooks:" not in status                                           # salt-okunur beceri


def test_prompts_use_the_batched_flow_and_packets():
    brain = ASSETS["agents/nexus-orchestrator.md"]
    assert "agentnexus task begin" in brain and "agentnexus task finish" in brain and "agentnexus brief" in brain
    assert "Task <ID>. Read <packet path> first and follow it." in brain
    assert "--kind fix" in brain and "agentnexus task sync" in brain
    for role in ("developer", "debugger", "database"):
        assert "Read your task packet first" in ASSETS[f"agents/nexus-{role}.md"], role
    assert len(brain) < 8200                                                # orkestratör istemi kısa tutulur


# --- komutlar ----------------------------------------------------------------------

@needs_git
def test_init_git_creates_a_repository_only_where_nothing_would_be_committed(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run("init", "--project-dir", empty, "--git") == 0
    assert git(empty, "log", "--format=%an|%s") == "AgentNexus|Initial commit (created by AgentNexus)"
    assert json.loads((empty / ".agentnexus" / "config.json").read_text("utf-8"))["integration"]["apply"] == "auto"

    files = tmp_path / "files"
    files.mkdir()
    (files / "notes.txt").write_text("mine\n", encoding="utf-8")
    capsys.readouterr()
    assert run("init", "--project-dir", files, "--git") == 0
    assert "does not commit your files" in capsys.readouterr().out
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=files, capture_output=True).returncode != 0
    assert "integration" not in json.loads((files / ".agentnexus" / "config.json").read_text("utf-8"))


def test_config_set_validates_and_is_limited_to_safe_keys(project, capsys):
    init_project(project)
    assert run("config", "set", "integration.apply", "auto", "--project-dir", project) == 0
    assert run("config", "set", "workspace.mode", "sideways", "--project-dir", project) == 1
    assert "must be one of" in capsys.readouterr().err
    raw = json.loads((project / ".agentnexus" / "config.json").read_text(encoding="utf-8"))
    assert raw["integration"] == {"apply": "auto"} and "workspace" not in raw
    with pytest.raises(SystemExit):
        run("config", "set", "quality_gates.require_tests", "false", "--project-dir", project)


@needs_git
def test_review_packet_of_a_workspace_task_lists_the_real_diff_and_touched_tests(repo, capsys):
    (repo / "test_app.py").write_text("assert True\n", encoding="utf-8")
    git(repo, "add", "test_app.py")
    git(repo, "commit", "-q", "-m", "test")
    run("task", "add", "change", "--agent", "developer", "--files", "src", "--files", "test_app.py",
        "--project-dir", repo)
    run("task", "begin", "T-0001", "--project-dir", repo)
    (ws(repo) / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (ws(repo) / "test_app.py").write_text("# weakened\n", encoding="utf-8")
    assert run("task", "verify", "T-0001", "--project-dir", repo, "--", PY, "-c", "print('ok')") == 0
    assert run("task", "packet", "T-0001", "--project-dir", repo) == 0
    packet = (repo / ".agentnexus" / "reviews" / "T-0001.md").read_text(encoding="utf-8")
    assert "- M `src/app.py`" in packet and "+VALUE = 2" in packet and "git tree of the task commit" in packet
    assert "Existing test files changed or deleted" in packet and "`test_app.py`" in packet
    assert str(ws(repo)) in packet


def test_sandbox_suggestion_allows_the_state_directory_and_protects_the_passphrase(project, capsys):
    init_project(project)
    capsys.readouterr()
    assert run("sandbox-settings", "--project-dir", project) == 0
    fs = json.loads(capsys.readouterr().out)["sandbox"]["filesystem"]
    assert fs["allowWrite"] == [str(state.state_dir(project))]
    assert any(p.endswith("approval.json") for p in fs["denyWrite"])
    assert any(p.replace("\\", "/").endswith(".git/config") for p in fs["denyWrite"])


def test_another_session_cannot_widen_an_active_tasks_scope():
    b = board_with_running()
    with pytest.raises(OwnershipError):
        b.add_scope("T-0001", ["other.py"], at(2), session="other-session")
    assert b.get("T-0001").files == ["a.py"]
    b.add_scope("T-0001", ["other.py"], at(3), session="s")              # görevi yürüten oturum
    b.add_scope("T-0001", ["third.py"], at(4))                           # oturumsuz: kullanıcının terminali
    assert b.get("T-0001").files == ["a.py", "other.py", "third.py"]


# --- yeniden yazılan komutlar gerçek bir kabukta ---------------------------------------

def _posix_shell() -> str | None:
    """Claude Code'un Bash aracının arkasındaki türden bir kabuk: POSIX'te bash, Windows'ta Git Bash."""
    if os.name == "nt":
        found = shutil.which("git")
        candidate = os.path.join(os.path.dirname(os.path.dirname(found)), "bin", "bash.exe") if found else ""
        return candidate if os.path.isfile(candidate) else None
    return shutil.which("bash")


@needs_git
@pytest.mark.skipif(_posix_shell() is None, reason="no POSIX shell (bash / Git Bash) available")
def test_rewritten_commands_really_run_in_a_posix_shell(repo):
    """Hook'un yeniden yazdığı komutlar kabukta gerçekten çalıştırılır (Windows'ta Git Bash ile):
    yazan ajanın komutu görev çalışma alanında koşar, orkestratörün komutu kimliği görür."""
    shell = _posix_shell()
    start(repo, ("a", "src"))
    spec = rewritten(hook(["guard-bash", "writer"], payload(repo, command="echo from-agent > marker.txt"), repo))
    done = subprocess.run([shell, "-c", spec["updatedInput"]["command"]], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert (ws(repo) / "marker.txt").read_text(encoding="utf-8").strip() == "from-agent"
    assert not (repo / "marker.txt").exists()                               # ana proje dizinine yazılmadı

    data = {"cwd": str(repo), "session_id": "s1", "agent_id": "orch-9", "agent_type": "nexus-orchestrator",
            "tool_input": {"command": 'agentnexus --version; echo "id=$AGENTNEXUS_AGENT_ID type=$AGENTNEXUS_AGENT_TYPE"'}}
    spec = rewritten(hook(["guard-bash", "orchestrator"], data, repo))
    env = {**os.environ, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}
    done = subprocess.run([shell, "-c", spec["updatedInput"]["command"]], cwd=repo, capture_output=True, text=True,
                          env=env)
    assert done.returncode == 0, done.stderr
    assert "id=orch-9 type=nexus-orchestrator" in done.stdout and "agentnexus" in done.stdout


@needs_git
def test_an_agent_cannot_take_a_second_task_by_writing_into_its_workspace(repo):
    """İnceleme bulgusu: T-0001'i yürüten ajan, T-0002'nin çalışma alanına yazarak onu da üstlenip
    asıl ajanını dışarıda bırakabiliyordu."""
    start(repo, ("a", "src/a.py"), ("b", "src/b.py"))
    assert hook(["guard-write"], payload(repo, agent="a1", file_path=str(ws(repo, "T-0001") / "src" / "a.py")),
                repo).returncode == 0
    grab = hook(["guard-write"], payload(repo, agent="a1", file_path=str(ws(repo, "T-0002") / "src" / "b.py")), repo)
    assert grab.returncode == 2 and b"you are working on T-0001" in grab.stderr
    assert TaskStore(repo).load().get("T-0002").claim is None               # üstlenilmedi
    assert hook(["guard-write"], payload(repo, agent="b2", file_path=str(ws(repo, "T-0002") / "src" / "b.py")),
                repo).returncode == 0                                        # asıl ajan çalışabiliyor
