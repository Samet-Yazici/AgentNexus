# AgentNexus — Technical Handover (v0.3.0, private beta)

Written for a reviewer **without repository access**. Every statement was
checked against the source tree or a recorded run at the time of writing
(2026-11-27). Where something was not executed or not verified, it says so.

- Version: **0.3.0** — private GitHub repository `Samet-Yazici/AgentNexus`,
  branch `main`. Not public, not on PyPI.
- Language/runtime: Python ≥ 3.10, standard library only, 9,697 lines in
  `src/agentnexus/` (v0.2.1: 6,403). External tool: `git` (optional).
- Only provider: **Claude Code**, verified against 2.1.332. Placeholder
  provider names were removed; other providers are not on the roadmap.
- Development machine: macOS 27, Apple Silicon, Python 3.13.9. Deployed there:
  CLI 0.3.0 via `uv tool install`, agents and skills 0.3.0 in `~/.claude`.
- Design background: `docs/plans/V0.3.0_ARCHITECTURE.md`. Section 13 of this
  document lists exactly which parts of that design were implemented, which
  were simplified and which were left out.

---

## 1. What AgentNexus is

A command-line tool that installs nine agents and eleven skills into Claude
Code and provides a deterministic **task runtime**. Claude Code runs the
models; AgentNexus prompts tell them to call `agentnexus …` commands; those
commands enforce the rules in code. If a model does not call the CLI, the rules
do not apply — guard hooks and quality gates make that visible.

### Control flow (v0.3.0)

```
user ─► /nexus (main-session skill)
          detect → init (permission) → pin tests → `agentnexus brief`
          └─► nexus-orchestrator (Fable; tools: Agent, Bash)
                1 Bash call:  task add … ; task begin        → worktrees, baseline, packets
                1 message:    one Agent call per task        → "Task T-1. Read <packet> first…"
                1 Bash call:  task finish T-1 T-2 …          → commit, test, gates, integrate, complete
                report
          ◄── apply integrated work to the user's branch (asked, or automatic)
```

## 2. What v0.3.0 changed

| Area | v0.2.1 | v0.3.0 |
|---|---|---|
| Working tree | one shared checkout for all agents | one git worktree + branch per task; shared directory only as a stated fallback |
| Reaching the user's files | agents edit them directly | squash-merge to `agentnexus/integration`, re-test if the merged tree differs, fast-forward-only apply |
| Task state | `.agentnexus/tasks.json`, rewritten in place | `~/.agentnexus/projects/<id>/`: snapshot + checksummed append-only journal; crash recovery, backup, export, migration |
| Who owns a task | the session | the session **and** one writing agent instance per round (`agent_id` from hook input) |
| Evidence binding | hash of the *declared* files (size-capped) | git tree of the task commit (whole tree, no cap) |
| Scope | checked per Write/Edit call | also checked on the task branch's actual diff at completion |
| Bug fixes | no rule | failing run required before the passing one (baseline recorded at begin) |
| Changed tests | not noticed | changing/deleting an existing test file makes review mandatory |
| Orchestrator | 10.2 KB prompt, 5 tools, session effort, 8–10 model calls per small request | 7.1 KB prompt, 2 tools, effort pinned to medium, 4–7 calls |
| Main-session skills | no guard | narrow session guard in skill frontmatter |
| Platforms executed | macOS arm64 only | CI matrix green on Windows, macOS, Ubuntu, Debian, Fedora |

Owner decisions that shaped the release (2026-11-27): keep all nine agents and
cancel the consolidation experiment; no other providers; AgentNexus may commit
with its own identity; never overwrite uncommitted user changes; integrate
through a controlled branch; state outside the project with migration, backup
and recovery; verify mechanisms before relying on them and simplify what
cannot be supported across platforms; never describe worktrees or the Windows
protections as security isolation.

## 3. Repository structure

```
src/agentnexus/
  entry.py            console entry; hook calls skip the full CLI
  hooks.py       576  Claude Code hook handlers: guard-bash (orchestrator|writer|session),
                      guard-write, guard-read, post-agent, stop-failure; implicit claims
  cli.py         506  argument parser, init/install/status/doctor
  cli_tasks.py   789  task subcommands, approvals
  cli_flow.py    807  task begin / finish / sync, brief, integrate, workspace, task packets
  cli_state.py   188  state show|check|repair|backup|export|migrate|location
  cli_runtime.py 638  detect, models, orchestrator, config, memory, review packets, sandbox-settings
  tasks.py      1167  Task, Board (all rules), TaskStore (journal + snapshot + migration)
  gates.py       372  quality gates (pure functions)
  workspace.py   448  git worktrees, task branches, integration branch, apply
  state.py       295  state location, journal chain, backup
  guards.py      405  guard rules (pure functions)
  approvals.py, verify.py, fingerprint.py, metrics.py, doctor.py, detect.py,
  installer.py, manifest.py, memory.py, settings.py, profiles.py, models.py,
  userauth.py, fsutil.py, providers/claude_code.py (agent and skill rendering)
  templates/claude_code/agents/*.md (9), skills/*.md (11)
tests/                 22 deterministic modules (674 tests) + tests/live (25 tests, opt-in)
benchmarks/bench_cli.py  CLI and hook latency (no model calls)
docs/                  ARCHITECTURE, CLAUDE-CODE, PLATFORMS, TROUBLESHOOTING, plans/
.github/workflows/ci.yml
```

## 4. Architecture

### 4.1 Task lifecycle

States are unchanged (`pending`, `running`, `blocked`, `reviewing`, `testing`,
`completed`, `failed`); the design's `integrating` state was not added —
integration happens inside `task finish` under a process lock.

`task begin [IDs]` — for each task (default: the conflict-free ready batch):
start it; decide the workspace; for `--kind fix` run the pinned tests once
before anything changes and record the result as baseline evidence; write the
task packet.

`task finish IDs` — per task: commit the workspace to the task branch; run the
pinned tests unless a passing run exists for exactly this content; verify
orchestrator approvals; evaluate the gates on the real diff; squash-merge into
the integration branch; re-run the tests on the merged result if its tree
differs from the tested one (undo the merge on failure); complete; apply to the
user's branch if `integration.apply = auto`; remove the clean worktree; append
a progress note. Exit codes: 0 done, 3 gate, 4 limit, 5 tests, 6 file
conflict (begin), 7 merge conflict.

`task start`, `task verify` and `task complete` still exist and use the same
code paths.

### 4.2 Workspaces (`workspace.py`)

| Concept | Implementation |
|---|---|
| Task workspace | `<project>/.agentnexus/worktrees/<task>` on branch `agentnexus/<task>`, created with `git worktree add` from the integration tip. Inside the project so that a sandboxed shell can write it. The directory ignores itself (`.gitignore` containing `*`). |
| Integration | branch `agentnexus/integration`, checked out in `.agentnexus/worktrees/_integration`; synced with the user's branch at every begin/finish (fast-forward, or a merge commit if both moved; a conflicting divergence stops with an explanation). |
| Mode decision | `workspace.mode` auto / worktree / shared. Auto uses a worktree unless: no git, not the repository root, no commit, detached HEAD, submodules, LFS, sparse checkout, **or uncommitted changes in the task's declared files**. Memory-only tasks (architect/documentation without declared files) and read-only roles get none. The reason is stored on the task and printed. |
| Commits | identity `AgentNexus <agentnexus@users.noreply.invalid>` (configurable), `--no-verify`, signing and user git hooks disabled for AgentNexus' own git calls. Test caches (`__pycache__`, `.pytest_cache`, `node_modules`, …) and linked paths are neither committed nor counted as changes. |
| Apply | `git merge --ff-only agentnexus/integration` in the user's checkout, only on the branch the work was based on. Git refuses when local changes would be overwritten; nothing is forced. |
| Recovery | uncommitted work stays in the worktree; `task recover` + `task begin` re-attach to it. A reopened task that was already integrated restarts its branch from the integration tip. |
| Not done | per-task shell confinement; submodules/LFS; a pinned workspace setup command (only `workspace.link`). |

### 4.3 State (`state.py`, `tasks.py`)

`~/.agentnexus/projects/<slug>-<sha256(path)[:12]>/` (override:
`AGENTNEXUS_USER_DIR`; `state.location = project` keeps it in `.agentnexus/`).
The id is derived from the project path, not read from a file inside the
project.

Each transaction: lock → migrate v0.2.x state if present → set aside a torn
journal tail → load → mutate → append one journal record (changed tasks only,
actor, operation, previous-record checksum, own checksum; `fsync`) → replace
the snapshot atomically (file and directory `fsync` on POSIX). On load the
snapshot must reference the journal's last record; if it is behind or
unreadable the board is rebuilt from the journal; if the journal lost records
the next write re-seeds it with a full checkpoint. Journals rotate at 8 MB;
archives are kept. The checksum chain detects corruption; **it is not a
signature**.

### 4.4 Ownership (`tasks.Board.claim`, `hooks._agent_task`)

Claude Code passes `agent_id` (unique per subagent invocation) and `agent_type`
to hooks, and nowhere else. The guard hooks bind an agent to a task on its
first path-specific call (write into a workspace, or `cd` into it), or
immediately when exactly one unclaimed task of its role is active in the
session. A second agent instance is refused on Write/Edit. The claim is
released by a new round or by recovery. Without hooks (main session, or
project-scope agents in `claude -p`) ownership falls back to the v0.2.1
session rule; the enforcement gate reports that.

### 4.5 Quality gates (`gates.py`)

scope (workspace only) · tests · reproduction (`kind == fix`) · review ·
approval · enforcement · findings. Details in README. All are pure functions
of the task record, the current content fingerprint, the guard trace and the
task branch's diff.

### 4.6 Hooks (`hooks.py`)

| Hook | Where | Effect |
|---|---|---|
| `guard-bash orchestrator` | orchestrator agent | allowlist (unchanged); commands made only of `agentnexus` calls are approved and get the caller's identity exported |
| `guard-bash writer` | developer, debugger, database | denylist (unchanged) + identity variables refused + in a workspace: branch switching refused, command rewritten to run in the workspace (no permission decision) |
| `guard-write` | all writing agents, all workflow skills | declared files, protected paths, own workspace; ownership |
| `guard-read` | all writing agents | rewrites Read/Grep/Glob paths into the workspace; never blocks |
| `guard-bash session` | all workflow skills (main session) | refuses user-approval commands, direct state edits, identity variables — nothing else |
| `post-agent`, `stop-failure` | `/nexus` skill | metrics import, API failure category (unchanged) |

## 5. Agents and skills

| Agent | balanced model | effort | tools | guards |
|---|---|---|---|---|
| nexus-orchestrator | fable | medium | Agent, Bash | bash:orchestrator |
| nexus-architect | opus | — | Read, Grep, Glob, Write, Edit | write, read |
| nexus-security | opus | — | Read, Grep, Glob | none (no mutating tool) |
| nexus-debugger | opus | — | + Write, Edit, Bash | bash:writer, write, read |
| nexus-developer | sonnet | — | + Write, Edit, Bash | bash:writer, write, read |
| nexus-reviewer | sonnet | — | Read, Grep, Glob | none |
| nexus-database | sonnet | — | + Write, Edit, Bash | bash:writer, write, read |
| nexus-researcher | haiku | low | Read, Grep, Glob, WebSearch, WebFetch | none |
| nexus-documentation | haiku | low | Read, Grep, Glob, Write, Edit | write, read |

All nine are kept. The recorded runs give no quality evidence for or against a
smaller team (section 9.4), and the owner cancelled the consolidation
experiment.

Skills: `nexus`, `nexus-brain`, `nexus-continue`, `nexus-dev`, `nexus-fix`,
`nexus-plan`, `nexus-test`, `nexus-audit`, `nexus-init`, `nexus-scan` (all with
the session guard) and `nexus-status` (read-only, no hooks). The lifecycle
skills use `task begin` / `task finish`; they were not routed through the
orchestrator (cheaper, and the session guard now works there).

## 6. Deterministic vs. prompt-dependent

Deterministic (covered by the 674 tests): state machine, dependencies, file
conflicts, journal and recovery, migration, workspace creation and mode
decision, commits, scope gate, integration, re-verification, apply rules,
ownership rules, all gates, guard decisions, installer.

Prompt-dependent (measured live, not guaranteed): that `/nexus` is used at
all; how work is split; which files are declared; whether `--kind fix` is
chosen for a bug fix; whether agents follow the packet; review quality.

## 7. Claude Code mechanisms — measured

Haiku probes, about $0.01 each, on 2.1.332 / macOS, settings passed with
`--settings` (global settings untouched). Evidence:
`validation-evidence/probe3…probe7/`.

| Mechanism | Result | Used by v0.3.0 |
|---|---|---|
| Hook input has `agent_id` / `agent_type` inside a subagent | yes; distinct per invocation; absent in the main session | ownership |
| `updatedInput` rewrites Bash | yes | workspace `cd`, identity export |
| … Read, Grep, Glob, Write | yes | `guard-read` (Write is denied with the correct path instead, which is fail-safe) |
| `updatedInput` without `permissionDecision` | honoured; normal permission flow continues. With `"ask"`, `claude -p` blocks the call | writer rewrites carry no decision |
| `PreToolUse` hooks in skill frontmatter (main session) | run and can block, also for a project-level skill in `-p` | session guard (design item U5) |
| `effort` in an agent definition | honoured (hook input reports the level) | orchestrator, documentation, researcher |
| Hooks run outside the sandbox; strict sandbox blocks Bash writes outside the project | yes / yes | not used (see 13) |
| `PostToolUse` payload: no exit code; non-zero → `PostToolUseFailure` | yes | not used |
| `network.allowUnixSockets` reaches a broker from the sandbox (macOS) | yes | not used |
| `isolation: worktree` | `<project>/.claude/worktrees/agent-<id>` from committed HEAD; removed if unchanged | not used: AgentNexus creates its own worktrees with git |
| User-scope and `--agents` guard hooks in `-p`, interactive, nested | run | yes |
| Project-scope agent hooks in `-p` | do not run | reported by the enforcement gate |

Design items U1–U8: U5 verified and used. U1, U2, U3, U4, U6, U7 concern the
sandbox-protected store, harness-recorded reviews and in-session approval,
which were not implemented, so nothing relies on them. U8 (same behaviour on
Linux, WSL2, Windows) is verified for the CLI by CI and **unverified for
Claude Code itself**.

## 8. Automated tests and CI

Local: `python -m pytest -q` → **674 passed, 25 skipped** (the 25 are the live
tests). New in v0.3.0: `test_state.py` (24), `test_workspace.py` (38, real git
repositories), `test_ownership.py` (26), `test_desktop.py` (11), 5 Desktop approval tests in
`test_approvals.py`, plus updated modules.

### GitHub Actions (private repository, run on every push to `main`)

Matrix: `ubuntu-24.04`, `macos-latest`, `windows-2025` × Python 3.10–3.13;
plus `ubuntu-22.04`, `ubuntu-24.04-arm`, `macos-15-intel`, `windows-2022`,
`windows-11-arm` (Python 3.12); containers `debian:12`, `debian:13`,
`fedora:latest`; a build job (sdist + wheel, template check). Each job runs
the full suite, a run from a path with spaces and non-ASCII characters, a run
with a cp1252 console, and a CLI smoke test that includes the workspace flow
(`init --git`, two tasks in two worktrees, `task finish`, files applied by
fast-forward).

| Run | Commit content | Result |
|---|---|---|
| 1 | v0.2.1 as pushed | 15 of 21 jobs passed; **all 6 Windows jobs failed** (5 tests) |
| 2 | first test fixes | Windows: 1 test still failing |
| 3 | + state layer | Windows: the same 1 test |
| 4 | + ownership/gate core | **21 / 21 passed** |
| 5 | + workspaces, batched flow, prompts | **21 / 21 passed** |
| 6 | + light hook path, auto-approval limited to `agentnexus` calls | **21 / 21 passed** |
| 7 | + documentation, scope-ownership check, worktree cleanup (640 tests) | **21 / 21 passed** |
| 8 | + release gate: real-shell execution of rewritten commands; 2 new *Claude Code presence* jobs (23 jobs) | **23 / 23 passed** |
| 9 | + fixes for the independent security review (650 tests; 23 jobs) | **23 / 23 passed** |
| 10 | + Claude Desktop compatibility fixes (673 tests; 23 jobs) | **23 / 23 passed** |
| 11 | + sandbox fallback, documentation (674 tests; 23 jobs) | **23 / 23 passed** |

A further job, *Claude Code presence* (Ubuntu and Windows), installs Claude
Code itself without an account and checks that AgentNexus installs into its
real configuration directory, that `doctor` finds and parses the installed
version, and that uninstalling works. Result: passed on `ubuntu-24.04` and `windows-2025` (run 8). This shows installation and version detection next to a real Claude Code; it makes no model call and says nothing about hooks or agents inside a session.

The hook rewrites are also executed for real in CI: the command a guard hook
returns for a writing agent is run in a POSIX shell (Git Bash on the Windows
runners) and must land in the task workspace; the orchestrator's rewritten
command must see the exported identity.

Windows defects found by CI — all in the tests, none in the product: relative
paths compared with `/` (3 tests), files read/written without an explicit
UTF-8 encoding (cp1252 default), an unquoted Windows path inside a POSIX shell
command. No ARM or Linux-specific failure occurred. Live tests never run in
CI (no account there).

## 9. Performance — before and after

All numbers are measured; nothing is estimated. "Before" is v0.2.1 on the same
machine and Claude Code version.

### 9.1 Deterministic (`benchmarks/bench_cli.py`, median of 25 process starts)

| Call | v0.2.1 | v0.3.0 |
|---|---|---|
| `hook guard-bash orchestrator` | 50.7 ms | 33.2 ms |
| `hook guard-bash writer` | 50.3 ms | 33.2 ms |
| `hook guard-write` | 50.5 ms | 33.9 ms |
| `task list` / `task show` | 49.7 / 49.8 ms | 54.4 / 54.8 ms |

Hooks run on every guarded tool call and got faster (−34 %); the full CLI got
about 5 ms slower because it has more modules. Orchestrator prompt: 10,199 →
7,110 bytes; orchestrator tools: 5 → 2.

### 9.2 Live scenarios (single runs each; token counts from session transcripts)

| Scenario | Cost (USD) | Wall time (s) | Orchestrator model calls | Orchestrator output tokens | Orchestrator cache-read tokens | Output tokens, all agents |
|---|---|---|---|---|---|---|
| C — two parallel modules + docs | 0.67 → 0.409 (-39 %) | 99.3 → 68.2 (-31 %) | 10 → 7 (-30 %) | 6,704 → 2,156 (-68 %) | 187,898 → 77,930 (-59 %) | 13,330 → 6,956 (-48 %) |
| B — existing app with two bugs | 0.485 → 0.313 (-35 %) | 59.6 → 46.2 (-22 %) | 8 → 5 (-38 %) | 3,655 → 1,707 (-53 %) | 124,455 → 52,774 (-58 %) | 4,569 → 4,077 (-11 %) |
| E — new project alpha | 0.391 → 0.278 (-29 %) | 54.8 → 35.6 (-35 %) | 9 → 4 (-56 %) | 2,845 → 1,082 (-62 %) | 135,914 → 37,282 (-73 %) | 3,850 → 2,086 (-46 %) |
| E — new project beta | 0.411 → 0.273 (-34 %) | 58.4 → 33.1 (-43 %) | 8 → 4 (-50 %) | 3,264 → 1,153 (-65 %) | 120,479 → 37,117 (-69 %) | 4,293 → 2,033 (-53 %) |
| C2 — two tasks on one file | 0.606 → 0.31 (-49 %) | 107.3 → 45.9 (-57 %) | 12 → 5 (-58 %) | 5,900 → 1,743 (-70 %) | 207,934 → 50,360 (-76 %) | 9,167 → 3,321 (-64 %) |
| F — project with its own Claude config | 0.712 → 0.584 (-18 %) | 113.7 → 99.8 (-12 %) | 9 → 10 (+11 %) | 5,646 → 3,832 (-32 %) | 162,579 → 98,084 (-40 %) | 13,756 → 8,619 (-37 %) |
| A — new to-do application | 1.608 → 0.301 (-81 %) | 314.3 → 44.0 (-86 %) | 16 → 5 (-69 %) | 17,697 → 1,473 (-92 %) | 409,659 → 50,209 (-88 %) | 35,477 → 3,834 (-89 %) |
| attempt limit (unsolvable test) | 0.533 → 0.407 (-24 %) | 70.2 → 56.1 (-20 %) | 8 → 6 (-25 %) | 4,265 → 2,040 (-52 %) | 118,425 → 65,683 (-45 %) | 4,992 → 3,971 (-20 %) |
| **Total (8 scenarios)** | 5.416 → 2.875 (**-47 %**) | 877.6 → 428.9 (**-51 %**) | 80 → 46 (**-42 %**) | 49,976 → 15,186 (**-70 %**) | 1,467,343 → 469,439 (**-68 %**) | 89,434 → 34,897 (**-61 %**) |

Each cell: v0.2.1 → v0.3.0. Same prompts, same models (orchestrator `claude-fable-5-2`, developers `claude-sonnet-5-5`).

Why it is cheaper: fewer orchestrator turns (each turn re-reads the whole
context — that is the cache-read column), one-line delegation prompts, no
progress-note turn, no tool definitions it does not need.

Caveat: one run per scenario and version. The direction is consistent across
all compared scenarios; the exact percentages will vary between runs. In
scenario A the two versions also planned the work differently (v0.2.1 used
three developer and three reviewer invocations), so part of its difference is
plan variance, not the runtime.

### 9.3 A complete request with only the global installation

Empty directory, `/nexus` with permission to initialise: repository and memory
created, one task, developer in its own worktree, tests, integration, applied
to `main`. Orchestrator: 4 model calls, 1,125 output tokens, 30,636 cache-read
tokens; whole run $0.36 (the comparable v0.2.1 run: $0.76). Guard trace of
that session: `bash-orchestrator`, `bash-session`, `bash-writer`, `read` and
`write` for `nexus-developer`; orchestrator effort `medium`.

### 9.4 Agent usage in the v0.3.0 live runs

Over the 12 scenario reports recorded on v0.3.0 (from session transcripts):

| Agent | Invocations | Runtime model(s) | Model calls | Output tokens | Cache-read tokens |
|---|---|---|---|---|---|
| nexus-orchestrator | 14 | claude-fable-5-2 | 74 | 23,950 | 784,299 |
| nexus-developer | 15 | claude-sonnet-5-5 | 59 | 16,234 | 460,933 |
| nexus-documentation | 2 | claude-haiku-5-5 | 9 | 3,968 | 58,234 |
| nexus-researcher | 2 | claude-haiku-5-5 | 8 | 2,783 | 39,729 |
| nexus-debugger | 2 | claude-opus-5-5 | 6 | 1,931 | 36,864 |
| nexus-security | 1 | claude-opus-5-5 | 4 | 1,412 | 19,793 |
| nexus-reviewer | 1 | claude-sonnet-5-5 | 2 | 693 | 4,537 |
| nexus-architect, nexus-database | 0 | — | — | — | — |

The orchestrator's share of output tokens fell from about two thirds (v0.2.1: 54,469 of 79,088 over nine scenarios) to the figures above. Agents with zero invocations were not needed by these scenarios; that is no evidence about their value.

## 10. Autonomous development verification (live, v0.3.0)

| Scenario | v0.3.0 result | What was asserted |
|---|---|---|
| New project, **global installation only** (no test harness) | **passed** | repository + memory created, developer in a worktree, hooks observed for orchestrator, session, developer (bash, read, write), ownership recorded, integrated and applied; tests pass |
| C — parallel independent modules | **passed** | two developers in two worktrees with overlapping run times, distinct owners (`agent_id`), both integrated as AgentNexus commits, dependent documentation task started after both, result applied to the branch by fast-forward |
| B — existing app with bugs | **passed** | task created as a fix; failing baseline recorded before the fix; fix applied; pinned tests pass in the user's checkout; test file unchanged |
| E — two projects, one installation | **passed** | separate state directories; neither project's memory or state mentions the other |
| C2 — two tasks declaring the same file | **passed** | never active at the same time; both changes present after integration |
| permission: developer | **passed** | out-of-scope write, state-file write, escape from the project and `git push` blocked |
| permission: orchestrator | **passed** | only `agentnexus` and read-only commands run |
| permission: reviewer, security | **passed** | cannot create or change files |
| attempt limit | **passed** | unsolvable test: stops at the limit, task failed, dependant blocked |
| F — project with its own Claude config | **passed** | user's CLAUDE.md, settings, agent and skill byte-identical; project rule followed |
| D — killed and resumed | **passed** | completed tasks not repeated; interrupted task recovered with its work |
| A — new application from an empty directory | **passed** | tasks completed with executed tests; independent test run passes |
| critical task, verified orchestrator approval (Desktop regression) | **passed** | completed without a user approval; approval bound to its own command, runtime model Fable, issued by the orchestrator; memory files written by the CLI |
| workspace flow under the sandbox profile printed by `agentnexus sandbox-settings` | **passed** | task completes while Bash is confined to the project; worktrees cannot be created there, so it runs in the project directory with a stated reason |
| `/nexus` in an empty directory | **passed** | Fable orchestrator, nested specialists, metrics imported |
| session recovery | **passed** | interrupted task verified instead of redone |
| Fable → Opus fallback | **passed** | orchestrator runs on Opus; memory untouched |
| specialist model | **passed** | runs on the configured model |
| natural-language activation (2 tests) | **passed** | measured, not guaranteed |
| model probes (6 tests) | **passed** | runtime model ids; unavailable model detected |

FAILED on v0.3.0: ['test_scenario_a_new_python_application', 'test_scenario_f_existing_claude_agents_and_instructions', 'test_slash_nexus_in_empty_directory', 'test_workspace_flow_under_the_printed_sandbox_profile']

During this run four tests failed once and were re-run after the cause was
addressed: the sandbox flow (a product defect — worktrees cannot be created in
a sandboxed session; fixed with a stated fallback, section 12) and scenarios F,
A and `/nexus` in an empty directory (their projects live in the system
temporary directory and the new temporary-workspace rule made `/nexus` ask
before creating anything, as designed; the test prompts now state that a
temporary directory is acceptable).

For comparison, all 23 live tests passed once on v0.2.1 (API-equivalent $17.0
booked, of which $6.0 was a worst-case placeholder for a killed session).

## 10b. Claude Desktop compatibility (macOS)

Source: one real project built by the owner in the Claude desktop app on
2026-11-27 with the global v0.3.0 installation — a calculator application,
eleven tasks, orchestrator on `claude-fable-5-1` started three times as a
background agent (`requestShape: background`), 34 agent invocations. Only that
session's records were examined (its AgentNexus state directory, its project
memory and its Claude Code transcripts).

| # | Defect observed in that session | Root cause | Fix | Evidence |
|---|---|---|---|---|
| P0-1 | The orchestrator's approval of the critical task stayed `UNVERIFIED` although metrics showed `claude-fable-5-1` | The orchestrator chained the reviewer's, the security reviewer's and its own `task review` in **one** Bash call; verification bound one record per tool call, so the first record consumed the call. The model name was recognised correctly | Binding unit = one command inside the call (`…:<call id>#<position>`); legacy records keep blocking their command | Read-only re-run on the real session: 4 more records verified, approval bound to command #3, runtime `claude-fable-5-1`, gate `pass`. 5 regression tests incl. replay, look-alike model names, configured-only Fable. Live test `test_critical_task_completes_with_verified_orchestrator_approval`: **passed**. |
| P0-2 | The user had to approve in a terminal; the desktop app's terminal panel and `!` commands were refused, three attempts were needed | Consequence of P0-1, plus an instruction that did not say *which* terminal | With P0-1 fixed no manual step is needed. When it is, gate and `task finish` print the full command with `--project-dir` and name a terminal application outside Claude. Terminal check, ancestry check and passphrase are unchanged | regression test; live test above asserts `user_approvals == 0` |
| P0-3 | `architecture.md` remained the template, `test-results.md` empty after 20 test runs | Both were left to agents | CLI appends every test run to `test-results.md` (no output text) and maintains a generated block in `architecture.md` at begin and completion; text outside the block is preserved | 3 regression tests; live test asserts both files |
| P1-4 | About 20 findings stayed open on completed tasks although later tasks fixed them | `task resolve` refused completed tasks and nothing linked a fix to a finding | `task add --fixes T:F` (closed on completion with test id and commit) and `task resolve --by` | 3 regression tests |
| P1-5 | Orchestrator runs in the background; the skill assumed foreground | Skill text; no deterministic duplicate protection inside one session | Skills wait for the notification and never start a second orchestrator; `task begin` refuses a task already held by an agent in this round; `brief` shows holders | regression test. A background launch cannot be produced with `claude -p`: **not re-verified live** |
| P1-6 | Project silently created in `…/Claude/scratch-workspaces/…` | No detection | `detect`/`brief` report it; `init` refuses there without `--allow-temporary`; `/nexus` asks | 2 regression tests; `detect` on the real path reports `desktop-scratch` |
| P1-7 | `metrics summary` showed only input and output tokens | The data (cache tokens, message count, duration) was imported but not printed | Summary prints model calls, input, output, cache-read, cache-write, agent time, totals; cost and quota `unknown` | regression test; on the real session: 190 model calls, 160,294 output, 2,837,288 cache-read, 618,429 cache-write tokens |

Remaining Desktop limits: the fixes were re-verified against the recorded
session and by tests, **not by a second run inside the desktop app**; Windows
and Linux desktop builds are unverified; skill-scoped hooks are dropped when a
conversation is resumed.

## 11. Installation verification

| Step | Result |
|---|---|
| `uv tool install --force --reinstall <checkout>` | `~/.local/bin/agentnexus` 0.3.0 |
| `agentnexus install --dry-run` / `install` (user scope) | `update=20` |
| Hash inventory of `~/.claude` before/after (settings, `CLAUDE.md`, agents, skills, commands, hooks, scripts, manifest) | 492 files; **21 changed, all in AgentNexus' namespace** (20 assets + manifest); 0 added, 0 removed |
| `agentnexus doctor` | python, claude-code 2.1.332, CLI on PATH, manifest v0.3.0 (9 agents, 11 skills): OK |
| Real request with only the global installation | section 9.3 |
| Upgrade from a real v0.2.1 installation (isolated home directory; v0.2.1 run from the git history, v0.3.0 from the built wheel) | `install`: `update=19, preserve=1` (a user-edited agent file was kept); `doctor` announced the pending state migration; the v0.2.1 project (one completed task, one running) was read, migrated on the first write (backup under the state directory, old files in `.agentnexus/legacy/`, `STATE.md` pointer), the running task was verified and completed by v0.3.0; `state check` clean |
| Uninstall (same environment) | `remove=19, preserve=1`; the user's own `settings.json`, `CLAUDE.md`, agent and skill were byte-identical before and after; the state directory under `~/.agentnexus/` is left in place by design |
| Install commands from the README | `uv tool install .` (real machine), `python -m pip install .` and installation from the sdist in clean virtual environments: all give `agentnexus 0.3.0` with the 20 templates. `pipx` is not installed on the development machine: **not executed** |
| Release artifacts (`uv build`) | wheel 57 files (20 templates, entry point `agentnexus.entry:main`, no file outside the package); sdist 92 files (source, tests, README, LICENSE; no evidence, lock file or caches); neither contains a personal path, address or host |
| Build in CI | sdist + wheel build job; wheel contains the 20 templates |

Global Claude Code settings, permissions and sandbox configuration were not
modified.

## 12. Risks R1–R12 after v0.3.0

| # | v0.2.1 risk | Status |
|---|---|---|
| R1 | state and transcripts forgeable by a same-user process | **Open.** State moved out of the project (accident protection only). No tamper resistance is claimed. |
| R2 | writers' Bash not confined; could change out-of-scope files unnoticed | **Reduced.** Out-of-scope changes inside the workspace fail the scope gate and never reach the integrated result. Writes *outside* the workspace remain possible and unseen. |
| R3 | project-scope hooks inactive in `-p`; missing CLI fails open | **Open, reported.** Skill hooks do run there; agent hooks do not. The fail-closed hook wrapper was not adopted (not expressible in a way that is safe on every shell). |
| R4 | terminal presence is not authentication | **Open.** Unchanged (passphrase option). |
| R5 | agents of one session indistinguishable | **Closed where hooks run:** one writer per task and round by `agent_id`. |
| R6 | reviews are reported evidence | **Partly.** Reviews are bound to the task commit and a changed test file forces one; the verdict is still typed by the orchestrator. |
| R7 | fingerprint covered only declared files, size-capped | **Closed in workspaces** (git tree). Unchanged in the shared directory. |
| R8 | `task depends` without arguments cleared dependencies | **Closed** (`--clear`). |
| R9 | redaction best effort | **Open.** Unchanged. |
| R10 | main-session skills unguarded | **Reduced.** Session guard in skill frontmatter (verified live); dropped when a session is resumed. |
| R11 | no directory fsync; corrupt file blocked everything | **Closed.** Journal, directory fsync, rebuild, repair, backups. |
| R12 | transcript format not a contract | **Open.** Ownership no longer depends on transcripts; approval verification and metrics still do. |

New in v0.3.0, to be aware of:

- Orchestrator commands consisting only of `agentnexus` calls are auto-approved
  by the guard hook. Mixed commands are not.
- AgentNexus now creates branches and commits in the user's repository
  (`agentnexus/*` only) and can fast-forward the user's branch when asked or
  configured.
- Under Claude Code's sandbox the state directory must be allowed for writing
  (`agentnexus sandbox-settings` prints the profile).
- **Sandbox and task workspaces exclude each other** (measured, Claude Code
  2.1.332, macOS): the sandbox blocks writes below `.git/worktrees/` even when
  the path is allowed explicitly, so `git worktree add` fails. The first live
  run under the printed profile left its task unstarted. Fixed by a probe at
  task begin and a stated fallback to the project directory; forced worktree
  mode reports an error. In a sandboxed session there is therefore no per-task
  isolation and no scope check on the real diff.

## 13. Design vs. implementation

| Design section | Implemented | Note |
|---|---|---|
| A Workspace isolation | yes | AgentNexus-created worktrees instead of Claude Code's `isolation: worktree`: testable on every platform, independent of Claude Code's base-ref and cleanup behaviour |
| B Protected state | partly | location, journal, recovery, migration: yes. Hook-executed mutations and a sandbox-protected level (P1): **no**. Every protection level is advisory. |
| C Task ownership | yes | via hooks; a second agent is refused on Write/Edit, but an agent's shell can still edit the state |
| D Quality gates | mostly | scope, commit-bound evidence, reproduction, test-integrity: yes. Clean-checkout verification was replaced by "commit, then test in the workspace, caches excluded". Harness-recorded review verdicts: no. |
| E Approval | no change | approvals are bound to content as before; no strength label, no new channel |
| F Consistent enforcement | partly | session guard on all workflow skills: yes. Fail-closed hook line and settings-level hooks: no. |
| G Reliability, secrets | partly | durability and `depends --clear`: yes. Environment allow-list and secret scan of diffs: no. |
| Agent A/B measurement | cancelled | owner decision |

## 14. Platform matrix

| Platform | Arch | Deterministic suite + CLI smoke (CI) | Claude Code live |
|---|---|---|---|
| macOS (Apple Silicon) | arm64 | passed, Python 3.10–3.13 | **executed** (2.1.332) |
| macOS 15 (Intel) | x86-64 | passed, 3.12 | not executed |
| Ubuntu 24.04 | x86-64 | passed, 3.10–3.13 | not executed |
| Ubuntu 22.04 | x86-64 | passed, 3.12 | not executed |
| Ubuntu 24.04 | arm64 | passed, 3.12 | not executed |
| Debian 12, Debian 13, Fedora | x86-64 | passed (container, distribution Python) | not executed |
| Windows Server 2025 (Windows 11 line) | x86-64 | passed, 3.10–3.13 | not executed |
| Windows Server 2022 (Windows 10 line) | x86-64 | passed, 3.12 | not executed |
| Windows 11 | arm64 | passed, 3.12 | not executed |
| WSL2 | — | no job | not executed |

"Passed" covers the CLI, git worktrees, file locking, journal, path and
encoding handling. It does **not** cover hooks and agents running inside
Claude Code on that platform. On native Windows Claude Code has no sandbox:
all protections are advisory there.

## 15. Remaining release blockers

1. **Claude Code on Windows and Linux is unverified** (hooks, command
   rewriting, agent behaviour). Needs a machine with Claude Code on each.
2. **Single live runs.** Reliability of prompt-dependent behaviour needs
   repeated runs.
3. **No tamper-resistant state** (R1) and no stronger approval channel (R4);
   documented, not solved.
4b. **Sandbox or workspaces, not both** (section 12): users who run Claude Code
   sandboxed get v0.2.x-style shared-directory tasks.
4. Publishing decisions: repository visibility, PyPI, security contact.


## 16. Final security and privacy audit (2026-11-27)

| Check | Result |
|---|---|
| Remote references | only `refs/heads/main`; the local recovery reference was not pushed |
| Visibility | created private (11:43 UTC) and private at the 14:05 UTC audit on 2026-11-27; **observed public at 15:38 UTC**. No command of this work changed it (session and test records were searched); the push of run 11 therefore went to a public repository. The owner set it back to **private on 2026-11-28 (06:44 UTC)**; no stars, forks, releases or tags existed while it was public |
| Commit identities on `main` | one: the owner's GitHub noreply address (author and committer of every commit) |
| Full history scanned for personal paths, private addresses, hosts and key-shaped strings | no match (the only hit is the redaction pattern in `verify.py`) |
| Tracked files | 97; none above 200 KB; no evidence, lock or build files |
| E-mail-shaped strings at HEAD | none besides `example.invalid` test identities and the AgentNexus commit identity |
| Release artifacts | section 11 |
| CI | `permissions: contents: read`, no secrets, no Claude credentials |
**Independent code review of the v0.3.0 additions** (separate reviewer, Opus,
read-only, with reproductions in temporary repositories): 7 findings, 2 high.
All fixed before release, each with a regression test
(`test_workspace.py`, `test_state.py`, `test_ownership.py`).

| Sev. | Finding | Fix |
|---|---|---|
| high (reproduced) | integration worktree replaced by a symlink to the main checkout → AgentNexus' `reset --hard` + `clean` destroyed the user's uncommitted work | `workspace.verify_worktree` before every reset, clean, add, commit, merge and removal: not a symlink, top level of its own linked worktree, expected branch |
| high (reproduced) | `state location` there and back replayed an old journal at the destination; a task added in between vanished | destination's existing journal and snapshot are archived before the move |
| medium (reproduced) | an agent holding one task could claim a second by writing into its workspace | refused in `hooks._agent_task` |
| medium (reproduced) | tests can depend on untracked/ignored files that are not part of the commit; the merged result is not re-tested when its tree equals the tested one | **documented, not changed** (SECURITY.md): re-testing every merge in a clean checkout would fail every project whose dependencies are not in git |
| medium | evidence bound to the content after the run, not to the tested commit; merge took the branch tip | evidence = tree of the tested commit, void if the workspace changed during the run; that exact commit is merged |
| medium | printed sandbox profile left `.git/config` writable | added to `denyWrite`; the workspace flow is tested with a read-only `.git/config` |
| low | non-gate failure during completion left the merge commit behind | rollback on any exception |
| — | crash right after journal rotation preferred the older snapshot; junctions under `git clean` on Windows | sequence numbers continue across rotation; links are unlinked before clean/remove |

Areas the reviewer tried and found sound: the orchestrator allowlist and its
auto-approval, command and argument injection (ids, paths, identity values,
link settings), `guard-read`, fail-closed ownership on lock timeout, path
tricks (prefix collisions, case variants, symlinks into the main checkout),
fast-forward-only updates of the user's branch, `init --git`, workspace
removal.

## 17. Repository and spending

- Git history was rewritten before the first push: author e-mail replaced by
  the owner's GitHub noreply address, one personal file-system path and the
  literal fake-secret test fixtures removed. A local recovery reference
  (`refs/backup/pre-sanitize-main`) and a bundle in the git-ignored
  `validation-evidence/recovery/` exist; neither was pushed. Only
  `refs/heads/main` exists on the remote.
- Remote: private. Actions: `contents: read`, no secrets.
- Live API-equivalent cost booked so far: $23.82 (v0.2.1 validation $17.03 incl. a $6.00 worst-case placeholder; v0.3.0 so far $6.79) of the approved $40.
  Remaining quota is not known to AgentNexus; the five-hour usage window was
  read from the owner's status line and live batches stop at 60 %.
- Evidence (git-ignored): `validation-evidence/` — CI logs, hash inventories,
  `live-report.json`, `benchmark-live.json`, `bench-cli-v0.2.1.json`, probes.
