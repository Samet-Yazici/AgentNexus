"""Global kurulum yaşam döngüsü (v0.2.1): ilk kurulum, tekrar, yükseltme, çakışma,
kaldırma, yarıda kesilen kurulumdan kurtarma, iç içe proje dizinleri.

Hepsi yalıtılmış sahte HOME'da çalışır; gerçek ~/.claude asla görülmez.
"""

import json

import pytest

import agentnexus
from agentnexus import installer
from agentnexus.cli import main
from agentnexus.detect import detect
from agentnexus.installer import CONFLICT, CREATE, PRESERVE, UNCHANGED, UPDATE, apply_plan, plan_install, plan_uninstall
from agentnexus.manifest import load_manifest
from agentnexus.profiles import resolve_models
from agentnexus.providers.claude_code import ClaudeCodeAdapter

ADAPTER = ClaudeCodeAdapter()
TOTAL = 20


def run(*args):
    return main([str(a) for a in args])


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def plan(target, profile="balanced", overrides=None):
    return plan_install(ADAPTER, target, profile, resolve_models(profile, overrides))


@pytest.fixture
def user_config(isolated_home):
    """Kullanıcının önceden var olan Claude Code yapılandırması."""
    claude = isolated_home / ".claude"
    (claude / "agents").mkdir(parents=True)
    (claude / "skills" / "my-skill").mkdir(parents=True)
    (claude / "commands").mkdir()
    files = {
        "settings.json": '{"model": "opus", "hooks": {}}',
        "CLAUDE.md": "# my rules\n",
        "agents/my-agent.md": "---\nname: my-agent\n---\nmine\n",
        "skills/my-skill/SKILL.md": "---\nname: my-skill\n---\nmine\n",
        "commands/deploy.md": "deploy steps\n",
        "keybindings.json": "[]",
    }
    for rel, content in files.items():
        (claude / rel).write_text(content, encoding="utf-8")
    return claude, files


def test_first_install_adds_only_namespaced_files(user_config, tmp_path, capsys):
    claude, files = user_config
    before = snapshot(claude)
    capsys.readouterr()
    assert run("install", "--project-dir", tmp_path, "--dry-run") == 0
    out = capsys.readouterr().out
    assert out.count("create") >= TOTAL and snapshot(claude) == before  # kuru çalışma hiçbir şey yazmaz
    assert run("install", "--project-dir", tmp_path) == 0
    after = snapshot(claude)
    added = sorted(set(after) - set(before))
    assert len(added) == TOTAL + 1 and "agentnexus/manifest.json" in added
    assert all(a.startswith(("agents/nexus-", "skills/nexus-", "skills/nexus/", "agentnexus/")) for a in added)
    assert {k: after[k] for k in before} == before  # kullanıcının hiçbir dosyası değişmedi


def test_repeated_install_is_a_no_op(user_config, tmp_path):
    claude, _ = user_config
    run("install", "--project-dir", tmp_path)
    first = snapshot(claude)
    first.pop("agentnexus/manifest.json")
    p = plan(claude)
    assert len(p.by_kind(UNCHANGED)) == TOTAL and not p.has_changes
    assert run("install", "--project-dir", tmp_path) == 0
    second = snapshot(claude)
    second.pop("agentnexus/manifest.json")
    assert first == second


def test_upgrade_updates_managed_files_and_removes_stale_ones(user_config, tmp_path, monkeypatch):
    claude, files = user_config
    # Eski sürüm kurulumu: farklı sürüm başlığı + artık üretilmeyen bir dosya.
    monkeypatch.setattr("agentnexus.providers.claude_code.__version__", "0.1.0")
    monkeypatch.setattr(installer, "__version__", "0.1.0")
    apply_plan(plan(claude), ADAPTER)
    manifest_path = claude / "agentnexus" / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    retired = claude / "skills" / "nexus-retired" / "SKILL.md"
    retired.parent.mkdir()
    retired.write_text("old skill", encoding="utf-8")
    from agentnexus.fsutil import sha256_text
    data["files"]["skills/nexus-retired/SKILL.md"] = sha256_text("old skill")
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    assert load_manifest(claude).version == "0.1.0"
    edited = claude / "agents" / "nexus-reviewer.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmy extra rule\n", encoding="utf-8")
    # undo() KULLANMA: sahte HOME yalıtımını da geri alırdı.
    monkeypatch.setattr("agentnexus.providers.claude_code.__version__", agentnexus.__version__)
    monkeypatch.setattr(installer, "__version__", agentnexus.__version__)

    upgrade = plan(claude)
    assert len(upgrade.by_kind(UPDATE)) == TOTAL - 1            # sürüm başlığı değişti
    assert [a.relpath for a in upgrade.by_kind(PRESERVE)] == ["agents/nexus-reviewer.md"]
    apply_plan(upgrade, ADAPTER)
    assert load_manifest(claude).version == agentnexus.__version__
    assert not retired.exists() and not retired.parent.exists()
    assert edited.read_text(encoding="utf-8").endswith("my extra rule\n")       # kullanıcı düzenlemesi korundu
    assert f"v{agentnexus.__version__}" in (claude / "agents" / "nexus-developer.md").read_text(encoding="utf-8")
    for rel, content in files.items():
        assert (claude / rel).read_text(encoding="utf-8") == content


def test_conflicts_are_reported_and_never_overwritten(user_config, tmp_path, capsys):
    claude, _ = user_config
    mine = claude / "agents" / "nexus-developer.md"
    mine.write_text("my own agent that happens to use this name", encoding="utf-8")
    capsys.readouterr()
    assert run("install", "--project-dir", tmp_path) == 2
    captured = capsys.readouterr()
    assert "conflict" in captured.out and "not managed by AgentNexus" in captured.out
    assert mine.read_text(encoding="utf-8") == "my own agent that happens to use this name"
    assert "agents/nexus-developer.md" not in load_manifest(claude).files
    assert run("uninstall", "--project-dir", tmp_path) == 0
    assert mine.exists()


def test_uninstall_restores_the_exact_previous_state(user_config, tmp_path):
    claude, _ = user_config
    before = snapshot(claude)
    run("install", "--project-dir", tmp_path)
    assert run("uninstall", "--project-dir", tmp_path, "--dry-run") == 0
    assert (claude / "agentnexus" / "manifest.json").exists()
    assert run("uninstall", "--project-dir", tmp_path) == 0
    assert snapshot(claude) == before
    assert not (claude / "agentnexus").exists() and not (claude / "skills" / "nexus").exists()


@pytest.mark.parametrize("crash_after", [1, 7, 19])
def test_interrupted_install_is_completed_by_the_next_run(user_config, monkeypatch, crash_after):
    """D4: süreç kurulumun ortasında ölürse sonraki `install` çakışma görmeden tamamlar."""
    claude, files = user_config
    real = installer.atomic_write_text
    written = {"n": 0}

    def flaky(path, text):
        if "manifest" not in str(path):
            if written["n"] >= crash_after:
                raise KeyboardInterrupt("process killed")
            written["n"] += 1
        real(path, text)

    monkeypatch.setattr(installer, "atomic_write_text", flaky)
    with pytest.raises(KeyboardInterrupt):
        apply_plan(plan(claude), ADAPTER)
    monkeypatch.setattr(installer, "atomic_write_text", real)

    partial = load_manifest(claude)
    assert partial is not None and len(partial.files) == crash_after   # manifesto diskle uyumlu
    resumed = plan(claude)
    assert not resumed.by_kind(CONFLICT) and not resumed.by_kind(PRESERVE)
    assert len(resumed.by_kind(CREATE)) == TOTAL - crash_after
    apply_plan(resumed, ADAPTER)
    assert len(load_manifest(claude).files) == TOTAL
    assert not plan(claude).has_changes
    apply_plan(plan_uninstall(ADAPTER, claude), ADAPTER)
    for rel, content in files.items():
        assert (claude / rel).read_text(encoding="utf-8") == content
    assert not any(p.name.startswith("nexus") for p in (claude / "agents").iterdir())


def test_file_written_but_not_recorded_is_adopted_not_a_conflict(user_config, monkeypatch):
    """En kötü an: dosya yazıldı, onu kaydedecek manifesto yazımından önce süreç öldü.
    Yazmadan ÖNCE tutulan "pending" günlüğü sayesinde dosyanın bize ait olduğu bilinir."""
    claude, _ = user_config
    real = installer.save_manifest
    calls = {"n": 0}

    def crash_on_second_save(*a, **k):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise KeyboardInterrupt("killed after the first file was written")
        real(*a, **k)

    monkeypatch.setattr(installer, "save_manifest", crash_on_second_save)
    with pytest.raises(KeyboardInterrupt):
        apply_plan(plan(claude), ADAPTER)
    monkeypatch.setattr(installer, "save_manifest", real)
    partial = load_manifest(claude)
    assert partial.files == {} and len(partial.pending) == 1
    orphan = [p for p in (claude / "agents").iterdir() if p.name.startswith("nexus-")]
    assert len(orphan) == 1
    resumed = plan(claude)
    assert not resumed.by_kind(CONFLICT)
    assert [a.reason for a in resumed.by_kind(UNCHANGED)] == ["interrupted write adopted"]
    apply_plan(resumed, ADAPTER)
    final = load_manifest(claude)
    assert len(final.files) == TOTAL and final.pending == []


def test_preexisting_identical_file_is_not_adopted_and_survives_uninstall(user_config):
    """İnceleme bulgusu: içerik özdeş diye sahiplenilen kullanıcı dosyası kaldırmada
    siliniyordu ("oluşturmadığı dosyayı silmez" güvencesiyle çelişki)."""
    claude, _ = user_config
    rendered = {a.relpath: a.content for a in ADAPTER.render_assets(resolve_models("balanced"))}
    mine = claude / "skills" / "nexus" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text(rendered["skills/nexus/SKILL.md"], encoding="utf-8")   # bayt-bayt aynı, ama kullanıcının
    p = plan(claude)
    assert [a.relpath for a in p.by_kind(CONFLICT)] == ["skills/nexus/SKILL.md"]
    apply_plan(p, ADAPTER)
    assert "skills/nexus/SKILL.md" not in load_manifest(claude).files
    apply_plan(plan_uninstall(ADAPTER, claude), ADAPTER)
    assert mine.is_file()


def test_interrupted_upgrade_does_not_freeze_files_as_user_modified(user_config, monkeypatch):
    claude, _ = user_config
    apply_plan(plan(claude, "economy"), ADAPTER)
    real = installer.save_manifest
    calls = {"n": 0}

    def crash_on_first_checkpoint(*a, **k):
        calls["n"] += 1
        raise KeyboardInterrupt

    monkeypatch.setattr(installer, "save_manifest", crash_on_first_checkpoint)
    with pytest.raises(KeyboardInterrupt):
        apply_plan(plan(claude, "maximum"), ADAPTER)   # ilk dosya yazıldı, manifesto eski kaldı
    monkeypatch.setattr(installer, "save_manifest", real)
    resumed = plan(claude, "maximum")
    assert not resumed.by_kind(PRESERVE), [a.relpath for a in resumed.by_kind(PRESERVE)]
    apply_plan(resumed, ADAPTER)
    assert load_manifest(claude).profile == "maximum" and not plan(claude, "maximum").has_changes


def test_interrupted_uninstall_can_be_finished(user_config, monkeypatch):
    claude, files = user_config
    apply_plan(plan(claude), ADAPTER)
    removal = plan_uninstall(ADAPTER, claude)
    for action in removal.actions[:8]:
        (claude / action.relpath).unlink()              # yarıda kalmış kaldırma
    assert run("uninstall", "--claude-dir", claude, "--project-dir", claude.parent) == 0
    assert not (claude / "agentnexus").exists()
    for rel, content in files.items():
        assert (claude / rel).read_text(encoding="utf-8") == content


# --- iç içe proje dizinleri ----------------------------------------------------

def test_nested_initialized_projects_resolve_to_the_nearest_root(tmp_path):
    outer = tmp_path / "mono"
    inner = outer / "services" / "billing"
    deep = inner / "src" / "pkg"
    deep.mkdir(parents=True)
    run("init", "--project-dir", outer)
    assert detect(deep)["project_root"] == str(outer.resolve())      # yalnız dış proje var
    run("init", "--project-dir", inner)
    assert detect(deep)["project_root"] == str(inner.resolve())      # en yakın kök kazanır
    assert detect(outer / "services")["project_root"] == str(outer.resolve())
    run("task", "add", "inner task", "--project-dir", inner)
    assert not (outer / ".agentnexus" / "tasks.json").exists()        # bellekler ayrı


def test_uninitialized_subdirectory_of_git_repo_uses_git_root(tmp_path):
    repo = tmp_path / "repo"
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "main.py").write_text("print(1)", encoding="utf-8")
    info = detect(sub)
    assert info["project_root"] == str(repo.resolve()) and info["kind"] == "existing" and info["git"]


def test_paths_with_spaces_and_unicode(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTNEXUS_SESSION", "s")
    project = tmp_path / "My Projects" / "Çalışma alanı ✓"
    project.mkdir(parents=True)
    assert run("init", "--project-dir", project) == 0
    assert run("install", "--scope", "project", "--project-dir", project) == 0
    assert run("task", "add", "Şema güncelle — «öncelikli»", "--files", "kaynak/şema dosyası.py",
               "--project-dir", project) == 0
    assert run("task", "start", "T-0001", "--project-dir", project) == 0
    capsys.readouterr()
    assert run("task", "show", "T-0001", "--project-dir", project, "--json") == 0
    task = json.loads(capsys.readouterr().out)
    assert task["title"] == "Şema güncelle — «öncelikli»" and task["files"] == ["kaynak/şema dosyası.py"]
    assert "Şema güncelle" in (project / ".agentnexus" / "memory" / "task-board.md").read_text(encoding="utf-8")
    assert detect(project)["kind"] == "initialized"
    assert run("doctor", "--scope", "project", "--project-dir", project, "--no-detect") == 0
