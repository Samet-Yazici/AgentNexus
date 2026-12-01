"""Yalnız geçici dosyalarla, model çağırmadan pilot paket kontrolü."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def learning_probe(project):
    # Bu örnek yalnız kontrolün geçici projesinde çalışır. CLI onay kapılarını değiştirmez.
    from agentnexus import learning
    learning.JOURNAL_ROTATE_BYTES = 1600
    store = learning.LearningStore(project)
    with store.transaction() as book:
        rule_id = book.propose(text="Keep amount values as integer cents", kind="convention",
                               source="user", files=["ledger.py"], roles=[],
                               evidence={"kind": "user-terminal"}, root=project)["id"]
    with store.transaction() as book:
        book.disable(rule_id, "pilot fixture")
    with store.transaction() as book:
        book.approve(rule_id, project)
    with store.transaction() as book:
        for i in range(20):
            rule = book.get(rule_id)
            book.add_evidence(rule, {"kind": "applied-ok", "task": f"T-{i:04d}"})
            book.save(rule, "applied")
    require(bool(list(store.dir.glob("learning-*.jsonl"))), "Öğrenme arşivi oluşmadı")
    require(not learning.check(project, {})["problems"], "Öğrenme zinciri doğrulanamadı")
    with store.transaction() as book:
        book.rollback(rule_id)
    require(store.load().get(rule_id)["status"] == learning.ARCHIVED, "Geri alma başarısız")
    require(not learning.check(project, {})["problems"], "Geri alma sonrası zincir bozuldu")


def main():
    base = Path(__file__).resolve().parent
    report = {"ok": False, "platform": platform.system(), "machine": platform.machine(),
              "python": platform.python_version(), "native_windows_checked": os.name == "nt",
              "live_model_calls": False, "real_claude_settings_modified": False, "checks": []}
    current_step = "Ön koşullar ve paket özeti"
    try:
        require(sys.version_info >= (3, 10), "Python 3.10 veya üzeri gerekiyor")
        require(shutil.which("git") is not None, "Git komutu bulunamadı; Git kurulumunu kontrol edin")
        manifest = json.loads((base / "PAKET.json").read_text(encoding="utf-8"))
        # Özet dosyası kaynağın imzası değildir; paketin dosya bütünlüğünü sınar.
        for name, digest in manifest["files_sha256"].items():
            require(Path(name).name == name, "Paket dosya adı geçersiz")
            require(hashlib.sha256((base / name).read_bytes()).hexdigest() == digest,
                    f"Paket dosyası değişmiş: {name}")
        wheel = base / manifest["wheel"]
        report["wheel_sha256"] = manifest["files_sha256"][wheel.name]
        report["version"] = manifest["version"]
        report["checks"].append(current_step)
        print("OK: " + current_step, flush=True)
        with tempfile.TemporaryDirectory(prefix="agentnexus-pilot-") as scratch:
            temp = Path(scratch).resolve()
            home, project, env_dir = temp / "home", temp / "proje alanı", temp / "venv"
            home.mkdir()
            project.mkdir()
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("AGENTNEXUS_", "CLAUDE_", "GIT_", "PYTHON"))
                   and k not in {"CLAUDECODE", "VIRTUAL_ENV"}}
            env.update(HOME=str(home), USERPROFILE=str(home), AGENTNEXUS_USER_DIR=str(home / ".agentnexus"),
                       AGENTNEXUS_LIVE="0", AGENTNEXUS_SESSION="pilot-offline",
                       PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                       GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_AUTHOR_NAME="AgentNexus Pilot", GIT_AUTHOR_EMAIL="pilot@example.invalid",
                       GIT_COMMITTER_NAME="AgentNexus Pilot", GIT_COMMITTER_EMAIL="pilot@example.invalid",
                       PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INDEX="1")
            current_step = "Geçici Python ortamı"
            # ensurepip çevrimdışı çalışır; ana Python kurulumuna paket eklenmez.
            subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-m", "venv", str(env_dir)],
                           env=env, cwd=temp, check=True, timeout=120,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            env["PATH"] = str(python.parent) + os.pathsep + env.get("PATH", "")
            env["VIRTUAL_ENV"] = str(env_dir)

            def run(label, command, *, expected=0, cwd=project, input=None):
                nonlocal current_step
                current_step = label
                result = subprocess.run([str(a) for a in command], cwd=cwd, env=env, input=input, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace", timeout=120)
                require(result.returncode == expected,
                        f"{label} (kod {result.returncode}): {(result.stderr or result.stdout)[-1800:]}")
                report["checks"].append(label)
                print("OK: " + label, flush=True)
                return result.stdout

            def cli(label, *args, expected=0):
                return run(label, [python, "-I", "-B", "-X", "utf8", "-m", "agentnexus", *args,
                                   "--project-dir", project], expected=expected)

            def hook(label, command, payload, *, expected=0):
                return run(label, [python, "-I", "-B", "-X", "utf8", "-m", "agentnexus", "hook", *command],
                           input=json.dumps(payload), expected=expected)

            run("Çevrimdışı wheel kurulumu", [python, "-I", "-B", "-X", "utf8", "-m", "pip", "install",
                                               "--no-index", "--no-deps", "--no-cache-dir", wheel])
            version = run("Paket sürümü", [python, "-I", "-B", "-X", "utf8", "-m", "agentnexus", "--version"])
            require(manifest["version"] in version, "Paket sürümü eşleşmiyor")
            run("Geçici Git deposu", ["git", "init", "-q", "-b", "main"])
            (project / ".gitignore").write_text(".agentnexus/\n__pycache__/\n", encoding="utf-8")
            (project / "check.py").write_text("from pathlib import Path\nassert Path('feature.txt').read_text() == 'pilot\\n'\nprint('ok')\n", encoding="utf-8")
            run("Geçici ilk kayıt", ["git", "add", "."])
            run("Geçici Git kaydı", ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "pilot base"])
            cli("Proje belleği", "init")
            config = project / ".agentnexus/config.json"
            raw = json.loads(config.read_text(encoding="utf-8"))
            raw.setdefault("quality_gates", {})["test_command"] = [str(python), "check.py"]
            config.write_text(json.dumps(raw) + "\n", encoding="utf-8")
            claude_dir = home / ".claude"
            (claude_dir / "agents").mkdir(parents=True)
            user_file = claude_dir / "agents/kendi-ajanim.md"
            user_file.write_text("pilot user fixture\n", encoding="utf-8")
            settings = claude_dir / "settings.json"
            settings_text = json.dumps({"pilot_fixture": True, "enabledPlugins": {"pilot@fixture": True}}) + "\n"
            settings.write_text(settings_text, encoding="utf-8")
            custom_skill = claude_dir / "skills/checkpoint/SKILL.md"
            custom_skill.parent.mkdir(parents=True)
            custom_text = "---\nname: checkpoint\ndescription: Save a checkpoint\ndisable-model-invocation: true\n---\nPRIVATE PILOT BODY\n"
            custom_skill.write_text(custom_text, encoding="utf-8")
            plugin = claude_dir / "plugins/cache/fixture/pilot/1.0"
            (plugin / ".claude-plugin").mkdir(parents=True)
            (plugin / ".claude-plugin/plugin.json").write_text('{"name":"pilot"}\n', encoding="utf-8")
            (plugin / "skills/design-3d").mkdir(parents=True)
            (plugin / "skills/design-3d/SKILL.md").write_text(
                "---\nname: design-3d\ndescription: Create a 3D design\n---\nPRIVATE PILOT BODY\n", encoding="utf-8")
            (claude_dir / "plugins/installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
                "pilot@fixture": [{"scope": "user", "installPath": str(plugin), "version": "1.0"}]}}), encoding="utf-8")
            cli("Sahte kullanıcıya kurulum", "install", "--scope", "user", "--profile", "economy")
            cli("Dosya güncelleme ve kurtarma kopyası", "install", "--scope", "user", "--profile", "balanced")
            require(any((home / ".agentnexus/install-recovery").rglob("*.md")), "Kurtarma kopyası yok")
            cli("Tekrarlı kurulum", "install", "--scope", "user")
            cli("Çevrimdışı ortam denetimi", "doctor", "--scope", "user", "--no-detect")
            agents = json.loads(cli("Dokuz ajan ve Fable", "agents-json"))
            require(len(agents) == 9 and agents["nexus-orchestrator"]["model"] == "fable", "Ajan profili değişmiş")
            require("Skill" in agents["nexus-developer"]["tools"] and "Skill" not in agents["nexus-orchestrator"]["tools"],
                    "Beceri araç sınırı değişmiş")
            require("guard-skill" in (claude_dir / "agents/nexus-developer.md").read_text(encoding="utf-8"),
                    "Ajan beceri kontrolü eksik")
            require("guard-write session" in (claude_dir / "skills/nexus/SKILL.md").read_text(encoding="utf-8"),
                    "Ana oturum yazma kontrolü eksik")
            listing = cli("Özel checkpoint becerisi kataloğu", "extensions", "list", "--query", "checkpoint", "--json")
            require("PRIVATE PILOT BODY" not in listing, "Beceri gövdesi kataloğa sızdı")
            require(any(i["id"] == "checkpoint" and not i["model_invocable"] for i in json.loads(listing)["items"]),
                    "Kullanıcıya özel checkpoint bulunamadı")
            listing = json.loads(cli("Etkin plugin becerisi", "extensions", "list", "--query", "pilot:design-3d", "--json"))
            require(any(i["id"] == "pilot:design-3d" for i in listing["items"]), "Etkin plugin bulunamadı")
            payload = {"cwd": str(project), "session_id": "pilot-offline", "tool_name": "Write",
                       "tool_input": {"file_path": str(project / ".claude/checkpoints/session.md")}}
            hook("Ana oturum özel checkpoint", ["guard-write", "session"], payload)
            payload["tool_input"]["file_path"] = str(project / ".agentnexus/tasks.json")
            hook("Yönetilen hafıza koruması", ["guard-write", "session"], payload, expected=2)
            bucket = claude_dir / "projects/pilot"
            payload["transcript_path"] = str(bucket / "pilot-offline.jsonl")
            payload["tool_input"]["file_path"] = str(bucket / "memory/MEMORY.md")
            hook("Transcript bağlı otomatik hafıza", ["guard-write", "session"], payload)
            payload["tool_input"]["file_path"] = str(claude_dir / "projects/other/memory/MEMORY.md")
            hook("Başka proje hafızası koruması", ["guard-write", "session"], payload, expected=2)
            cli("Model adlarının yerel kontrolü", "models", "check", "--json")
            cli("Görev oluşturma", "task", "add", "pilot feature", "--agent", "developer", "--files", "feature.txt")
            cli("Ayrı görev çalışma alanı", "task", "begin", "T-0001")
            worktree = project / ".agentnexus/worktrees/T-0001"
            require(worktree.is_dir(), "Ayrı Git çalışma alanı oluşmadı")
            actor = {"cwd": str(worktree), "session_id": "pilot-offline", "agent_id": "pilot-developer",
                     "agent_type": "nexus-developer", "tool_name": "Write",
                     "tool_input": {"file_path": str(worktree / "checkpoints/session.md")}}
            hook("Alt ajan kapsamı koruması", ["guard-write", "session"], actor, expected=2)
            actor.update(tool_name="Skill", tool_input={"skill": "pilot:design-3d"})
            hook("Göreve bağlı plugin becerisi", ["guard-skill"], actor)
            actor["tool_input"] = {"skill": "checkpoint"}
            hook("Kullanıcıya özel beceri koruması", ["guard-skill"], actor, expected=2)
            (worktree / "feature.txt").write_text("pilot\n", encoding="utf-8")
            cli("Gerçek yerel test ve görev bitirme", "task", "finish", "T-0001")
            task = json.loads(cli("Tamamlanan görev kanıtı", "task", "show", "T-0001", "--json"))
            require(task["state"] == "completed", "Görev tamamlanmadı")
            cli("Bütünleştirme", "integrate", "--apply")
            require((project / "feature.txt").read_text() == "pilot\n", "Bütünleştirme dosyası yok")
            run("Öğrenme arşivi ve geri alma", [python, "-I", "-B", "-X", "utf8", Path(__file__).resolve(),
                                               "--learning-probe", project])
            cli("Öğrenme günlüğü denetimi", "learn", "doctor", "--json")
            cli("Sahte kullanıcıdan kaldırma", "uninstall", "--scope", "user")
            require(user_file.read_text() == "pilot user fixture\n", "Kullanıcı dosyası değişti")
            require(settings.read_text(encoding="utf-8") == settings_text, "Claude ayarı değişti")
            require(custom_skill.read_text(encoding="utf-8") == custom_text, "Özel checkpoint becerisi değişti")
            require(not (claude_dir / "agents/nexus-developer.md").exists(), "Kaldırma eksik")
            report["checks"].append("Sahte kullanıcı dosyaları ve ayarları korundu")
        report["ok"] = True
    except Exception as exc:
        report["failed_step"] = current_step
        # Rapor kişisel dizinleri veya ham süreç çıktısını içermez.
        report["error_type"] = type(exc).__name__
        print("BAŞARISIZ: " + str(exc), flush=True)
    result_path = base / "KONTROL-SONUCU.json"
    result_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SONUÇ: " + ("BAŞARILI" if report["ok"] else "BAŞARISIZ"), flush=True)
    print("Rapor: KONTROL-SONUCU.json", flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--learning-probe":
        learning_probe(Path(sys.argv[2]))
    else:
        raise SystemExit(main())
