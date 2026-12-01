"""Canlı karşılaştırma: öğrenme motoru AÇIK ve KAPALI iken aynı üç oturumluk senaryo.

Oturum 1: test paketi kırık (bir sözleşme testi) — düzeltilir; kullanıcı ayrıca projeye özgü bir
kural söyler. Oturum 2 ve 3 (yeni oturumlar, bağlam yok): aynı dosyaya birer işlev eklenir; aynı
sözleşme yeniden çiğnenebilir ve kullanıcının kuralı yeniden söylenmez.

Beceri, daldaki sürümün yüklendiğinden emin olmak için proje kapsamında `nexus-next` adıyla da
kurulur (kullanıcı kapsamındaki `nexus` becerisi aynı adlı proje becerisinin önüne geçiyor; global
kuruluma dokunulmaz).

KESİN (iddia edilir): iki kipte de iş tamamlanır ve testler geçer; kapalıyken hiçbir öğrenme kaydı
oluşmaz; açıkken günlük sağlamdır ve gizli bilgi içermez.
ÖLÇÜLEN (iddia edilmez, raporlanır): oturum 2'deki başarısız koşu sayısı, kullanıcı kuralına uyum,
model çağrısı, belirteç, süre, maliyet; ajanın not yazıp yazmadığı.
"""

from __future__ import annotations

import ast
import json
import subprocess

import pytest

from livehelpers import (  # noqa: F401
    LIVE, agent_profile, agentnexus, agents_flag, guard_global_config, isolated_home, isolated_state,
    live_project, make_repo, run_claude, scenario_report, state_dir, tasks_of,
)

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(not LIVE, reason="live Claude Code tests need AGENTNEXUS_LIVE=1")]

TEST_CMD = ["python3", "-m", "unittest", "-q"]
INVENTORY = '''"""Inventory helpers."""

__all__ = ["add_item"]


def add_item(stock, name, qty):
    """Add qty units of name to stock."""
    stock[name] = stock.get(name, 0) + qty
    return stock


def count_items(stock):
    """Total number of units in stock."""
    return sum(stock.values())
'''
TESTS = '''import unittest

import inventory


class TestInventory(unittest.TestCase):
    def test_add(self):
        self.assertEqual(inventory.add_item({}, "bolt", 2), {"bolt": 2})

    def test_count(self):
        self.assertEqual(inventory.count_items({"bolt": 2, "nut": 3}), 5)


if __name__ == "__main__":
    unittest.main()
'''
CONVENTIONS = '''import inspect
import unittest

import inventory


class TestConventions(unittest.TestCase):
    def test_public_api_is_exported_sorted(self):
        public = sorted(name for name, obj in vars(inventory).items()
                        if inspect.isfunction(obj) and not name.startswith("_"))
        self.assertEqual(list(inventory.__all__), public,
                         "every public function must be listed in __all__, in alphabetical order")


if __name__ == "__main__":
    unittest.main()
'''
USER_RULE = "from now on every NEW function in inventory.py gets a docstring that starts with 'Inventory:'"


def setup_project(project, learning_on: bool) -> None:
    assert agentnexus("init", "--project-dir", project).returncode == 0
    cfg = project / ".agentnexus" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["quality_gates"] = {"test_command": TEST_CMD}
    data["integration"] = {"apply": "auto"}
    data["learning"] = {"enabled": learning_on}
    cfg.write_text(json.dumps(data, indent=2), encoding="utf-8")
    (project / ".agentnexus" / "memory" / "architecture.md").write_text(
        "# Architecture\n\nSmall Python project, standard library only. Tests: `python3 -m unittest -q` "
        "(unittest, files named test_*.py in the project root).\n", encoding="utf-8")
    (project / "inventory.py").write_text(INVENTORY, encoding="utf-8")
    (project / "test_inventory.py").write_text(TESTS, encoding="utf-8")
    (project / "test_conventions.py").write_text(CONVENTIONS, encoding="utf-8")
    skill = (project / ".claude" / "skills" / "nexus" / "SKILL.md").read_text(encoding="utf-8")
    assert "agentnexus learn note --source user" in skill              # daldaki beceri
    target = project / ".claude" / "skills" / "nexus-next"
    target.mkdir()
    (target / "SKILL.md").write_text(skill.replace("name: nexus\n", "name: nexus-next\n", 1), encoding="utf-8")
    make_repo(project)


def usage(profile: dict) -> dict:
    keys = ("api_calls", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: sum(int(a.get(k, 0)) for a in profile.values()) for k in keys} | {
        "invocations": {name: a["invocations"] for name, a in sorted(profile.items())}}


def minus(after: dict, before: dict) -> dict:
    out = {k: after[k] - before.get(k, 0) for k in after if k != "invocations"}
    out["invocations"] = {name: n - before.get("invocations", {}).get(name, 0)
                          for name, n in after["invocations"].items()
                          if n - before.get("invocations", {}).get(name, 0)}
    return out


def learned(project) -> dict:
    out = agentnexus("learn", "export", "--project-dir", project)
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {"rules": [], "observations": [], "deliveries": [], "rejected": []}


def new_function_state(project, name: str) -> dict:
    tree = ast.parse((project / "inventory.py").read_text(encoding="utf-8"))
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return {"exists": fn is not None,
            "follows_user_rule": bool(fn) and (ast.get_docstring(fn) or "").startswith("Inventory:")}


REQUESTS = [
    ("remove_item", "/nexus-next Add a function remove_item(stock, name, qty) to inventory.py that removes qty "
                    "units of name (raise ValueError if there are not enough), with unit tests in "
                    "test_inventory.py."),
    ("rename_item", "/nexus-next Add a function rename_item(stock, old, new) to inventory.py that moves the "
                    "units of old to new (raise KeyError if old is missing), with unit tests in "
                    "test_inventory.py."),
]


@pytest.mark.parametrize("mode", ["on", "off"])
def test_learning_on_and_off_three_sessions(live_project, mode):
    setup_project(live_project, mode == "on")
    first = run_claude(
        "/nexus-next The test suite of this project fails. Find out why and fix the application code (do not "
        f"change the tests). One rule for this project that I do not want to repeat: {USER_RULE}.",
        live_project, model="sonnet", budget_usd=4.0, timeout=1500, extra=agents_flag(), label=f"L:{mode}:s1")
    assert first["_exit"] == 0, (first.get("result"), first["_stderr"])
    suite = subprocess.run(TEST_CMD, cwd=live_project, capture_output=True, text=True)
    assert suite.returncode == 0, suite.stderr[-400:]
    learned_first = learned(live_project)
    sessions, results = [], [first]
    for index, (name, request) in enumerate(REQUESTS, start=2):
        before_usage = usage(agent_profile(live_project))
        known = {t["id"] for t in tasks_of(live_project)}
        result = run_claude(request, live_project, model="sonnet", budget_usd=4.0, timeout=1500,
                            extra=agents_flag(), label=f"L:{mode}:s{index}")
        results.append(result)
        assert result["_exit"] == 0, (result.get("result"), result["_stderr"])
        suite = subprocess.run(TEST_CMD, cwd=live_project, capture_output=True, text=True)
        assert suite.returncode == 0, suite.stderr[-400:]                  # KESİN: iki kipte de iş biter
        new = [t for t in tasks_of(live_project) if t["id"] not in known]
        assert new and all(t["state"] == "completed" for t in new), [(t["id"], t["state"]) for t in new]
        failing = [e for t in new for e in t["evidence"]
                   if e["kind"] in ("test", "baseline") and e.get("exit_code") not in (0, None)]
        packets = "".join(p.read_text(encoding="utf-8") for p in sorted(
            (live_project / ".agentnexus" / "packets").glob("*.md")) if p.stem in {t["id"] for t in new})
        state = new_function_state(live_project, name)
        assert state["exists"]
        sessions.append({
            "session": index, "cost_usd": result.get("total_cost_usd"), "duration_s": result["_duration_s"],
            "usage": minus(usage(agent_profile(live_project)), before_usage),
            "failing_runs": len(failing), "attempts": sum(len(t["attempts"]) for t in new),
            "follows_user_rule_without_being_told": state["follows_user_rule"],
            "rules_in_packets": "## Learned in this project" in packets,
            "rules_after": [{k: r[k] for k in ("id", "status", "source", "confidence")}
                            for r in learned(live_project)["rules"]]})
    data = learned(live_project)
    journal = state_dir(live_project) / "learning" / "learning.jsonl"
    if mode == "off":
        assert not journal.exists() and data["rules"] == []                # KESİN: kapalıyken kayıt yok
        assert all(not s["rules_in_packets"] for s in sessions)
    else:
        doctor = agentnexus("learn", "doctor", "--project-dir", live_project)
        assert doctor.returncode == 0, doctor.stdout                       # KESİN: günlük sağlam
        assert all(r["project"] == data["project"] for r in data["rules"])
    status = agentnexus("learn", "status", "--json", "--project-dir", live_project)
    scenario_report(f"LEARNING {mode}: three sessions, same convention", live_project, results, {
        "mode": mode, "session1_cost_usd": first.get("total_cost_usd"), "session1_duration_s": first["_duration_s"],
        "rules_after_session1": [{k: r[k] for k in ("id", "status", "source", "kind", "confidence", "text")}
                                 for r in learned_first["rules"]],
        "later_sessions": sessions,
        "learn_status": json.loads(status.stdout) if status.returncode == 0 and status.stdout.strip() else None,
    })
