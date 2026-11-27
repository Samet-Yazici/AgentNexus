"""Canlı entegrasyon testleri (AGENTNEXUS_LIVE=1). Hesap kullanımı harcar.

Her test neyi kanıtladığını ve neyi KANITLAMADIĞINI belgeler. Prompt-güdümlü
davranış (modelin skill'i seçmesi, ajanları doğru kullanması) olasılıksaldır;
bu testler onu ölçer, garanti etmez.
"""

from __future__ import annotations

import json

import pytest

from agentnexus.models import live_probe

from livehelpers import (  # noqa: F401  (fixture'lar modül düzeyinde içe alınınca kullanılabilir)
    LIVE, agentnexus, families, guard_global_config, isolated_home, live_project, run_claude, runtime_models,
    session_subagents,
)

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(not LIVE, reason="live Claude Code tests need AGENTNEXUS_LIVE=1")]


# 1. Model kullanılabilirliği ve gerçek çalışma modeli ---------------------------

@pytest.mark.parametrize("model,family", [("fable", "fable"), ("opus", "opus"), ("sonnet", "sonnet"),
                                          ("haiku", "haiku")])
def test_model_available_and_runtime_verified(model, family, guard_global_config):
    """Kanıtlar: takma ad hesapta çalışıyor; modelUsage'daki gerçek model aynı aileden."""
    r = live_probe(model)
    assert r["available"], r
    assert r["runtime_matches_request"], r
    assert all(family in m for m in r["runtime_models"]), r


def test_unavailable_model_is_detected_not_faked(guard_global_config):
    r = live_probe("claude-nonexistent-9-9")
    assert not r["available"] and r["runtime_models"] == [] and r["api_error_status"] == 404


def test_native_fallback_for_unavailable_main_model(tmp_path, guard_global_config):
    """Kanıtlar: Claude Code'un yerleşik --fallback-model zinciri, erişilemeyen ana
    modelde gerçekten yedeğe geçiyor ve modelUsage bunu gösteriyor.
    Kanıtlamaz: kota (429) durumunda geçiş — belgelere göre o durumda geçiş yok."""
    r = run_claude("Reply with the single word OK.", tmp_path, model="claude-nonexistent-9-9",
                   fallback="haiku", budget_usd=0.5, extra=["--max-turns", "1"])
    assert r.get("is_error") is False, r
    assert families(r) == {"haiku"}, runtime_models(r)


# 2. Uzman ajan çağrısı ve yapılandırılmış model --------------------------------

def test_specialist_agent_runs_on_configured_model(live_project):
    """Kanıtlar: proje kapsamında kurulan nexus-documentation ajanı çağrılıyor ve
    yapılandırılmış modeli (balanced: haiku) gerçekten kullanılıyor."""
    r = run_claude("Use the nexus-documentation agent to create a file NOTES.md whose only content is the "
                   "word hello. Do nothing else.", live_project, model="sonnet", budget_usd=1.0)
    assert r["_exit"] == 0, r
    assert (live_project / "NOTES.md").is_file(), r.get("result")
    assert "haiku" in families(r), runtime_models(r)


# 3. Boş dizinde /nexus: algılama, izinli init, Fable orkestrasyonu ---------------

def test_slash_nexus_in_empty_directory(live_project):
    """Kanıtlar: /nexus boş dizini algılayıp (verilen izinle) belleği başlatıyor,
    Fable orkestratörü çalışıyor ve işi bir uzmana devrediyor; görev grafiği
    kalıcı. Kanıtlamaz: her istekte aynı ajan seçimi (prompt-güdümlü)."""
    prompt = ("/nexus I authorize initializing AgentNexus project memory in this directory. "
              "Create hello.py with a function hello() returning 'hello', and test_hello.py using unittest. "
              "Test command: python3 -m unittest -q. Keep it minimal.")
    r = run_claude(prompt, live_project, model="sonnet", budget_usd=6.0, timeout=1500)
    assert r["_exit"] == 0, (r.get("result"), r["_stderr"])
    assert (live_project / ".agentnexus" / "config.json").is_file()
    assert (live_project / "hello.py").is_file()
    fams = families(r)
    assert "fable" in fams, f"orchestrator did not run on Fable: {runtime_models(r)}"
    subs = session_subagents(r)
    orch = [x for x in subs if x["agent"] == "nexus-orchestrator"]
    assert orch and all(any("fable" in m for m in x["models"]) for x in orch), subs
    nested = [x for x in subs if (x["agent"] or "").startswith("nexus-") and x["agent"] != "nexus-orchestrator"]
    assert nested and all(x["depth"] == 2 for x in nested), f"no nested specialist delegation: {subs}"
    # Skill'e özel PostToolUse hook'u bitmiş alt ajanların gerçek modellerini içe aldı.
    events = [json.loads(line) for line in
              (live_project / ".agentnexus" / "metrics.jsonl").read_text(encoding="utf-8").splitlines()]
    imported = {e["agent"]: e["runtime_models"] for e in events if e["event"] == "agent_invocation"}
    assert "nexus-orchestrator" in imported and any("fable" in m for m in imported["nexus-orchestrator"]), imported
    tasks = json.loads((live_project / ".agentnexus" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    assert tasks, "no task recorded"
    assert any(t["state"] == "completed" for t in tasks), [(t["id"], t["state"]) for t in tasks]
    executed = [e for t in tasks for e in t["evidence"] if e.get("source") == "executed"]
    assert executed, "no executed verification evidence"


# 4. Doğal dille tetikleme (ölçüm) ----------------------------------------------

def test_natural_language_activation(live_project):
    """Ölçer: /nexus yazılmadan, yalnız açıklamaya dayanarak Claude'un skill'i
    seçip seçmediği. Bu bir GARANTİ değildir; başarısızlık raporlanır."""
    assert agentnexus("init", "--project-dir", live_project).returncode == 0
    r = run_claude("Add a file calc.py with a function add(a, b) that returns a + b, plus a unittest test. "
                   "Test command: python3 -m unittest -q.", live_project, model="sonnet", budget_usd=6.0,
                   timeout=1500)
    assert r["_exit"] == 0, r.get("result")
    tasks_file = live_project / ".agentnexus" / "tasks.json"
    used_agentnexus = tasks_file.is_file() and json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"]
    assert used_agentnexus, ("natural-language request did not activate AgentNexus "
                             f"(models used: {runtime_models(r)})")


def test_natural_language_activation_with_user_claude_md_hint(live_project):
    """Ölçer: kullanıcı kendi CLAUDE.md'sine tek satırlık bir yönlendirme eklerse
    (AgentNexus bunu ASLA kendisi yazmaz) doğal dil isteği /nexus'u tetikliyor mu."""
    assert agentnexus("init", "--project-dir", live_project).returncode == 0
    (live_project / "CLAUDE.md").write_text(
        "For any development request in this project, use the /nexus skill (AgentNexus) instead of "
        "editing files directly.\n", encoding="utf-8")
    r = run_claude("Add a file calc.py with a function add(a, b) that returns a + b, plus a unittest test. "
                   "Test command: python3 -m unittest -q.", live_project, model="sonnet", budget_usd=6.0,
                   timeout=1500)
    assert r["_exit"] == 0, r.get("result")
    tasks_file = live_project / ".agentnexus" / "tasks.json"
    assert tasks_file.is_file() and json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"], runtime_models(r)


# 5. Oturum kurtarma --------------------------------------------------------------

def test_session_recovery_preserves_completed_and_verifies_interrupted(live_project):
    """Kanıtlar: önceki oturumda yarıda kalmış görev (bayat nabız) yeni bir Claude
    oturumunda tespit edilip tekrar yapılmadan doğrulanıyor; tamamlanmış görev
    yeniden çalıştırılmıyor."""
    p = str(live_project)
    assert agentnexus("init", "--project-dir", p).returncode == 0
    for args in (["task", "add", "Write README", "--agent", "documentation", "--files", "README.md"],
                 ["task", "start", "T-0001", "--session", "old"],
                 ["task", "complete", "T-0001", "--session", "old"],
                 ["task", "add", "Create util.py with double(x) returning 2*x", "--agent", "developer",
                  "--files", "util.py", "--files", "test_util.py"],
                 ["task", "start", "T-0002", "--session", "old"]):
        r = agentnexus(*args, "--project-dir", p)
        assert r.returncode == 0, (args, r.stdout, r.stderr)
    # Önceki oturum işi bitirmiş ama kaydedememiş: dosyalar var.
    (live_project / "README.md").write_text("# demo\n", encoding="utf-8")
    (live_project / "util.py").write_text("def double(x):\n    return 2 * x\n", encoding="utf-8")
    (live_project / "test_util.py").write_text(
        "import unittest\nfrom util import double\n\n\nclass T(unittest.TestCase):\n"
        "    def test_double(self):\n        self.assertEqual(double(2), 4)\n", encoding="utf-8")
    tasks_path = live_project / ".agentnexus" / "tasks.json"
    data = json.loads(tasks_path.read_text(encoding="utf-8"))
    data["tasks"][1]["heartbeat_at"] = "2020-01-01T00:00:00+00:00"
    tasks_path.write_text(json.dumps(data), encoding="utf-8")
    before_util = (live_project / "util.py").read_text(encoding="utf-8")

    r = run_claude("/nexus-continue Test command: python3 -m unittest -q. Only resume and finish the "
                   "interrupted work; do not start anything new.", live_project, model="sonnet",
                   budget_usd=4.0, timeout=1500)
    assert r["_exit"] == 0, r.get("result")
    tasks = {t["id"]: t for t in json.loads(tasks_path.read_text(encoding="utf-8"))["tasks"]}
    assert tasks["T-0001"]["state"] == "completed"
    assert [h["to"] for h in tasks["T-0001"]["history"]].count("running") == 1  # tamamlanan tekrar edilmedi
    assert tasks["T-0002"]["state"] == "completed", tasks["T-0002"]["history"][-3:]
    assert any(e.get("source") == "executed" and e["exit_code"] == 0 for e in tasks["T-0002"]["evidence"])
    assert (live_project / "util.py").read_text(encoding="utf-8") == before_util  # var olan iş yeniden yazılmadı


# 6. Fable erişilemezken orkestratör yedeği --------------------------------------

def test_orchestrator_falls_back_when_fable_unavailable(live_project):
    """Kanıtlar: orkestratör modeli erişilemezse (burada var olmayan bir fable kimliği
    ile canlandırılır) Claude Code'un belgelenmiş alt ajan yedek zinciri Opus'a
    geçiyor. Kanıtlamaz: kota tükenmesi (429) — o durumda yerleşik geçiş yoktur
    ve `agentnexus orchestrator use opus` elle uygulanır."""
    r0 = agentnexus("install", "--scope", "project", "--project-dir", live_project,
                    "--model", "orchestrator=claude-fable-0-0")
    assert r0.returncode == 0, r0.stderr
    assert agentnexus("init", "--project-dir", live_project).returncode == 0
    r = run_claude("/nexus-brain Create a file ping.txt containing the word pong. No tests needed.",
                   live_project, model="sonnet", fallback="opus", budget_usd=4.0, timeout=1200)
    assert r["_exit"] == 0, r.get("result")
    assert "opus" in families(r), runtime_models(r)
    assert "fable" not in families(r)
    orch = [x for x in session_subagents(r) if x["agent"] == "nexus-orchestrator"]
    assert orch and all(any("opus" in m for m in x["models"]) for x in orch), session_subagents(r)
