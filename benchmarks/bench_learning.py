"""Öğrenme motorunun deterministik maliyeti (model çağrısı yok).

Kullanım: python benchmarks/bench_learning.py <agentnexus-ikilisi> [tekrar]

Ölçülenler:
* `task begin` + `task finish` süresi: öğrenme kapalı / açık (kural yok) / açık (kapsamda 50 kural).
* Görev paketinin boyutu: kuralsız, bütçeli aktarım ve "tüm hafızayı gönder" karşılaştırması.
* 1000 kurallı bir depoda ilgili kuralların seçilme süresi; kural başına günlük boyutu.
"""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path

CHECK = "import sys\nsys.exit(0)\n"
GIT = {"GIT_AUTHOR_NAME": "Bench", "GIT_AUTHOR_EMAIL": "bench@example.invalid",
       "GIT_COMMITTER_NAME": "Bench", "GIT_COMMITTER_EMAIL": "bench@example.invalid"}


def sh(cmd, cwd, env, check=True):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", check=check)


def make(tmp: Path, name: str, binary: str, env: dict) -> Path:
    proj = tmp / name
    proj.mkdir()
    sh(["git", "init", "-q", "-b", "main"], proj, env)
    (proj / "check.py").write_text(CHECK, encoding="utf-8")
    (proj / "ledger.py").write_text("AMOUNT = 1\n", encoding="utf-8")
    (proj / ".gitignore").write_text(".agentnexus/\n", encoding="utf-8")
    sh(["git", "add", "-A"], proj, env)
    sh(["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base"], proj, env)
    sh([binary, "init", "--project-dir", str(proj)], proj, env)
    sh([binary, "config", "test-command", "--project-dir", str(proj), "--", sys.executable, "check.py"], proj, env)
    sh([binary, "config", "set", "integration.apply", "auto", "--project-dir", str(proj)], proj, env)
    return proj


def cycle(binary: str, proj: Path, env: dict, i: int) -> tuple[float, float, int]:
    """Bir görev: begin + finish. (begin ms, finish ms, paket baytı)."""
    sh([binary, "task", "add", f"change {i}", "--agent", "developer", "--files", "ledger.py",
        "--project-dir", str(proj)], proj, env)
    task = f"T-{i:04d}"
    t = time.perf_counter()
    sh([binary, "task", "begin", task, "--project-dir", str(proj)], proj, env)
    begin = (time.perf_counter() - t) * 1000
    packet = (proj / ".agentnexus" / "packets" / f"{task}.md").stat().st_size
    (proj / ".agentnexus" / "worktrees" / task / "ledger.py").write_text(f"AMOUNT = {i + 1}\n", encoding="utf-8")
    t = time.perf_counter()
    sh([binary, "task", "finish", task, "--project-dir", str(proj)], proj, env)
    return begin, (time.perf_counter() - t) * 1000, packet


def main() -> None:
    binary = os.path.abspath(sys.argv[1])
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 7
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        home = tmp / "home"
        home.mkdir()
        env = {**os.environ, **GIT, "HOME": str(home), "USERPROFILE": str(home),
               "AGENTNEXUS_USER_DIR": str(home / ".agentnexus"), "AGENTNEXUS_SESSION": "bench"}
        for key in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR", "AGENTNEXUS_STATE_DIR"):
            env.pop(key, None)
        os.environ.update({k: env[k] for k in ("HOME", "USERPROFILE", "AGENTNEXUS_USER_DIR", "AGENTNEXUS_SESSION")})
        from agentnexus import learning
        from agentnexus.settings import load_settings

        out: dict = {"repeats": n, "flow_ms": {}, "packet_bytes": {}}
        for label, rules, on in (("learning off", 0, False), ("learning on, no rules", 0, True),
                                 ("learning on, 50 rules in scope", 50, True)):
            proj = make(tmp, label.replace(" ", "_").replace(",", ""), binary, env)
            if not on:
                # `config set learning.*` yalnız kullanıcının terminalinde çalışır; ölçüm dosyayı doğrudan yazar.
                cfg = proj / ".agentnexus" / "config.json"
                raw = json.loads(cfg.read_text(encoding="utf-8"))
                raw["learning"] = {"enabled": False}
                cfg.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
            if rules:
                store = learning.LearningStore(proj, load_settings(proj))
                with store.transaction() as book:
                    for i in range(rules):
                        book.propose(text=f"Function number {i} in ledger.py validates field{i} before writing "
                                          f"value{i} to the store", kind="convention", source="user",
                                     files=["ledger.py"], roles=[], evidence={"kind": "user-correction"},
                                     root=proj)
            runs = [cycle(binary, proj, env, i) for i in range(1, n + 1)]
            out["flow_ms"][label] = {"begin_median": round(statistics.median(r[0] for r in runs), 1),
                                     "finish_median": round(statistics.median(r[1] for r in runs), 1)}
            out["packet_bytes"][label] = int(statistics.median(r[2] for r in runs))
            if rules:
                book = learning.LearningStore(proj, load_settings(proj)).load()
                chosen = learning.select(book, ["ledger.py"], "developer")
                every = learning.relevant(book, ["ledger.py"], "developer")
                out["delivery"] = {
                    "relevant_rules": len(every), "delivered_rules": len(chosen),
                    "delivered_tokens_est": sum(learning.est_tokens(learning.packet_line(r)) for r in chosen),
                    "whole_memory_tokens_est": sum(learning.est_tokens(learning.packet_line(r)) for r in every),
                    "budget_tokens": book.cfg["packet_budget_tokens"]}
                journal = learning.LearningStore(proj).journal
                out["journal_bytes_per_rule_event"] = round(journal.stat().st_size / max(1, len(
                    journal.read_bytes().splitlines())))
        big = make(tmp, "big", binary, env)
        store = learning.LearningStore(big, load_settings(big))
        with store.transaction() as book:
            for i in range(1000):
                rule = {"id": f"L-{i + 1:04d}", "schema": 1, "project": book.project, "status": "active",
                        "kind": "convention", "source": "user", "text": f"Module m{i}.py keeps table{i} sorted",
                        "scope": {"files": [f"src/m{i % 100}.py"], "roles": []}, "tasks": [],
                        "evidence": [{"kind": "user-correction"}], "commit": None, "sigs": [], "risk": "low",
                        "risk_reasons": [], "confidence": 55, "breakdown": [], "conflicts_with": [], "stale": "",
                        "basis": {}, "approved": False, "harmful": "", "note": ""}
                book.emit("rule", "bench", rule)
        samples = []
        for _ in range(n):
            t = time.perf_counter()
            loaded = store.load()
            learning.select(loaded, ["src/m7.py"], "developer")
            samples.append((time.perf_counter() - t) * 1000)
        out["load_and_select_1000_rules_ms"] = round(statistics.median(samples), 1)
        out["journal_bytes_1000_rules"] = store.journal.stat().st_size
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
