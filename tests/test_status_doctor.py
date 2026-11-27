"""status / doctor: kullanıcı ve proje kapsamı ayrı tespit, JSON çıktı, bellek sağlığı."""

import json

import pytest

from agentnexus.cli import main

TOTAL = 18


def run(*args):
    return main([str(a) for a in args])


def status_json(capsys, *args):
    capsys.readouterr()
    assert run("status", *args, "--json") == 0
    return json.loads(capsys.readouterr().out)


def doctor_json(capsys, *args):
    capsys.readouterr()
    code = run("doctor", *args, "--no-detect", "--json")
    return code, json.loads(capsys.readouterr().out)


def test_project_scope_install_is_detected_without_flags(isolated_home, project, capsys):
    """v0.1.0 hatası: proje kapsamı kurulum 'Installed: no' görünüyordu."""
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    data = status_json(capsys, "--project-dir", project)
    assert data["installed"] is True and data["effective_scope"] == "project"
    assert data["file_count"] == TOTAL
    scopes = {i["scope"]: i for i in data["installations"]}
    assert scopes["user"]["installed"] is False
    assert scopes["project"]["installed"] is True
    assert len(scopes["project"]["agents"]) == 8 and len(scopes["project"]["skills"]) == 10
    assert "nexus-brain" in scopes["project"]["skills"]
    # İnsan okur çıktı da iki kapsamı ayrı gösterir.
    capsys.readouterr()
    run("status", "--project-dir", project)
    out = capsys.readouterr().out
    assert "[user]" in out and "not installed" in out and "[project]" in out and "10 skills" in out


def test_user_scope_install_detected(isolated_home, project, capsys):
    run("install", "--project-dir", project)
    data = status_json(capsys, "--project-dir", project)
    assert data["effective_scope"] == "user"
    assert data["target_dir"] == str(isolated_home / ".claude")


def test_both_scopes_reported_separately_project_wins(isolated_home, project, capsys):
    run("install", "--project-dir", project, "--profile", "economy")
    run("install", "--scope", "project", "--project-dir", project, "--profile", "maximum")
    data = status_json(capsys, "--project-dir", project)
    assert data["effective_scope"] == "project" and data["profile"] == "maximum"
    profiles = {i["scope"]: i["profile"] for i in data["installations"]}
    assert profiles == {"user": "economy", "project": "maximum"}
    code, doc = doctor_json(capsys, "--project-dir", project)
    assert code == 0
    assert any(c["name"] == "installation" and "both" in c["detail"] for c in doc["checks"])


def test_explicit_scope_limits_inspection(isolated_home, project, capsys):
    run("install", "--scope", "project", "--project-dir", project)
    data = status_json(capsys, "--scope", "user", "--project-dir", project)
    assert [i["scope"] for i in data["installations"]] == ["user"]
    assert data["installed"] is False


def test_missing_and_modified_managed_files(isolated_home, project, capsys):
    run("install", "--scope", "project", "--project-dir", project)
    target = project / ".claude"
    (target / "skills" / "nexus-fix" / "SKILL.md").unlink()
    (target / "agents" / "nexus-reviewer.md").write_text("edited", encoding="utf-8")
    data = status_json(capsys, "--project-dir", project)
    proj = next(i for i in data["installations"] if i["scope"] == "project")
    assert proj["missing"] == ["skills/nexus-fix/SKILL.md"]
    assert proj["modified"] == ["agents/nexus-reviewer.md"]
    code, doc = doctor_json(capsys, "--project-dir", project)
    names = {c["name"]: c for c in doc["checks"]}
    assert code == 0
    assert names["missing-files[project]"]["status"] == "warn"
    assert names["user-modified[project]"]["status"] == "warn"


def test_doctor_not_installed_anywhere_warns(project, capsys):
    code, doc = doctor_json(capsys, "--project-dir", project)
    assert code == 0 and doc["ok"]
    assert any(c["name"] == "installation" and c["status"] == "warn" for c in doc["checks"])


def test_memory_health_reports_tasks_and_interruptions(isolated_home, project, capsys, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s1")
    run("init", "--project-dir", project)
    run("task", "add", "a", "--project-dir", project)
    run("task", "start", "T-0001", "--project-dir", project)
    tasks_path = project / ".agentnexus" / "tasks.json"
    data = json.loads(tasks_path.read_text())
    data["tasks"][0]["heartbeat_at"] = "2020-01-01T00:00:00+00:00"
    tasks_path.write_text(json.dumps(data))
    status = status_json(capsys, "--project-dir", project)
    mem = status["project_memory"]
    assert mem["task_counts"]["running"] == 1 and mem["interrupted"] == ["T-0001"]
    code, doc = doctor_json(capsys, "--project-dir", project)
    assert any(c["name"] == "interrupted-tasks" for c in doc["checks"])


def test_doctor_fails_on_corrupt_task_store(project, capsys):
    run("init", "--project-dir", project)
    (project / ".agentnexus" / "tasks.json").write_text("{broken")
    code, doc = doctor_json(capsys, "--project-dir", project)
    assert code == 1
    assert any(c["name"] == "task-store" and c["status"] == "fail" for c in doc["checks"])
    data = status_json(capsys, "--project-dir", project)
    assert data["project_memory"]["tasks_error"]


def test_doctor_fails_on_invalid_runtime_settings(project, capsys):
    run("init", "--project-dir", project)
    cfg = project / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text())
    data["self_healing"] = {"max_attempts": -1}
    cfg.write_text(json.dumps(data))
    code, doc = doctor_json(capsys, "--project-dir", project)
    assert code == 1
    assert any(c["name"] == "runtime-settings" for c in doc["checks"])


def test_status_and_doctor_write_nothing(isolated_home, project, capsys):
    run("init", "--project-dir", project)
    before = sorted(p for p in project.rglob("*"))
    home_before = sorted(p for p in isolated_home.rglob("*"))
    status_json(capsys, "--project-dir", project)
    doctor_json(capsys, "--project-dir", project)
    assert sorted(p for p in project.rglob("*")) == before
    assert sorted(p for p in isolated_home.rglob("*")) == home_before


@pytest.mark.parametrize("cmd", ["status", "doctor"])
def test_claude_dir_still_supported(claude_dir, project, cmd, capsys):
    run("install", "--claude-dir", claude_dir, "--project-dir", project)
    capsys.readouterr()
    extra = ["--no-detect"] if cmd == "doctor" else []
    assert run(cmd, "--claude-dir", claude_dir, "--project-dir", project, *extra, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    if cmd == "status":
        assert data["installed"] and data["effective_scope"] == "explicit"
    else:
        assert any(c["name"] == "manifest[explicit]" and c["status"] == "ok" for c in data["checks"])
