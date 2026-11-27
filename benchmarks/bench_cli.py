"""CLI ve hook gecikmesi ölçümü (deterministik; model çağrısı yok).

Kullanım: python benchmarks/bench_cli.py <agentnexus-ikilisi> [tekrar]
Her ölçüm ayrı bir süreç başlatır — Claude Code her araç çağrısında hook'u böyle çalıştırır.
"""
import json, os, statistics, subprocess, sys, tempfile, time

def run(binary, args, stdin=b"", cwd=None, env=None):
    t = time.perf_counter()
    p = subprocess.run([binary, *args], input=stdin, capture_output=True, cwd=cwd, env=env)
    return (time.perf_counter() - t) * 1000, p.returncode

def main():
    binary = os.path.abspath(sys.argv[1]); n = int(sys.argv[2]) if len(sys.argv) > 2 else 25
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home"); proj = os.path.join(tmp, "proj"); os.makedirs(home); os.makedirs(proj)
        env = {**os.environ, "HOME": home, "USERPROFILE": home, "AGENTNEXUS_USER_DIR": os.path.join(home, ".agentnexus"),
               "AGENTNEXUS_SESSION": "bench"}
        for k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR"): env.pop(k, None)
        subprocess.run([binary, "init", "--project-dir", proj], capture_output=True, env=env, check=True)
        for i in range(20):
            subprocess.run([binary, "task", "add", f"task {i}", "--files", f"src/m{i}.py", "--project-dir", proj],
                           capture_output=True, env=env, check=True)
        subprocess.run([binary, "task", "start", "T-0001", "--project-dir", proj], capture_output=True, env=env, check=True)
        bash = json.dumps({"cwd": proj, "session_id": "bench", "tool_name": "Bash",
                           "tool_input": {"command": "agentnexus task list --json"}}).encode()
        wbash = json.dumps({"cwd": proj, "session_id": "bench", "tool_name": "Bash",
                            "tool_input": {"command": "python3 -m pytest -q"}}).encode()
        write = json.dumps({"cwd": proj, "session_id": "bench", "tool_name": "Write",
                            "tool_input": {"file_path": os.path.join(proj, "src", "m0.py")}}).encode()
        cases = {
            "version": (["--version"], b""),
            "hook guard-bash orchestrator": (["hook", "guard-bash", "orchestrator"], bash),
            "hook guard-bash writer": (["hook", "guard-bash", "writer"], wbash),
            "hook guard-write": (["hook", "guard-write"], write),
            "task list": (["task", "list", "--project-dir", proj], b""),
            "task show": (["task", "show", "T-0001", "--project-dir", proj], b""),
            "task heartbeat": (["task", "heartbeat", "T-0001", "--project-dir", proj], b""),
        }
        out = {}
        for name, (args, stdin) in cases.items():
            run(binary, args, stdin, proj, env)  # ısınma
            samples = [run(binary, args, stdin, proj, env)[0] for _ in range(n)]
            out[name] = {"median_ms": round(statistics.median(samples), 1), "p90_ms": round(sorted(samples)[int(n * 0.9) - 1], 1),
                         "min_ms": round(min(samples), 1)}
        print(json.dumps({"binary": binary, "runs": n, "results": out}, indent=2))

if __name__ == "__main__":
    main()
