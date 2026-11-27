# AgentNexus — Technical Handover (v0.2.1)

Written for a reviewer **without repository access**. Every statement here was
checked against the source tree at the time of writing (2026-11-27), not copied
from earlier summaries. Where something was *not* executed or *not* verified,
it says so.

- Version: **0.2.1** (unreleased, local only — nothing has been pushed or published)
- Language/runtime: Python ≥ 3.10, standard library only, 6,099 lines in `src/agentnexus/`
- Only provider: **Claude Code** (verified against 2.1.332). Codex / Gemini CLI are placeholders that raise "not implemented".
- Development machine: macOS 27, Apple Silicon (arm64), Python 3.13.9

---

## 1. What AgentNexus is

A CLI (`agentnexus`) that

1. **installs** nine agent definitions and eleven skills into a Claude Code
   configuration directory (user scope `~/.claude` or project scope
   `<project>/.claude`), tracked by a manifest with SHA-256 hashes;
2. gives each project a **memory** directory `.agentnexus/`;
3. provides a **deterministic task runtime** (`agentnexus task …`) that the
   agents call: task graph, states, file-scope conflicts, quality gates, bounded
   correction attempts, session ownership and recovery;
4. provides **guard hook handlers** that Claude Code calls before an agent's
   tool call, and observation hooks that import usage metrics.

AgentNexus never calls a model. Claude Code runs the agents; the prompts tell
them to use the CLI; the CLI enforces rules on what is recorded through it.

### Control flow

```
user: "/nexus <request>"  (or plain language; Claude decides to invoke the skill)
  └─ skill `nexus` (main session, user's model)
       agentnexus detect → ask permission → agentnexus init → pin test command
       └─ Agent tool → nexus-orchestrator  (subagent, model: fable in `balanced`)
            plans graph: agentnexus task add / next / start
            └─ Agent tool (nested, depth 2) → nexus-developer / -debugger / -reviewer / …
            validates: agentnexus task verify / packet / review / finding / complete
```

## 2. Repository structure

```
pyproject.toml                 version 0.2.1, no runtime dependencies
src/agentnexus/
  cli.py            455  argparse front end; init/install/uninstall/status/doctor/metrics; `--` splitting
  cli_tasks.py      706  `agentnexus task …`; exit codes; verify; approve; approval verification glue
  cli_runtime.py    727  detect, models, orchestrator, agents-json, hook handlers, config, memory, review packet
  tasks.py          928  Task, Board (all rules), TaskStore (lock + atomic I/O)
  gates.py          244  quality gates (pure functions)
  approvals.py      229  transcript-based verification of who issued a review/approval
  guards.py         338  PreToolUse guard rules (pure functions)
  fingerprint.py     86  content digest of a task's declared files
  verify.py         150  runs the test command, parses failing tests, redacts secrets
  metrics.py        351  metrics.jsonl, transcript parsing/import, summaries
  installer.py      278  plan → apply for install/uninstall, resumable
  manifest.py        84  install manifest (hashes, pending journal)
  doctor.py         284  per-scope installation inspection, memory health, checks
  detect.py         130  project classification and root discovery
  models.py         103  static model validation, live probe, quota = unknown
  profiles.py       155  roles, model profiles, fallback chain
  settings.py       112  validated quality_gates / self_healing / recovery settings
  memory.py         136  .agentnexus/ creation and config loading
  fsutil.py         140  hashing, safe_join, atomic write, OS file lock
  providers/claude_code.py 355  agent/skill specs, frontmatter, guard hooks, agents_json
  templates/claude_code/agents/*.md (9)   skills/*.md (11)
tests/              16 deterministic test modules + tests/live/ (2 modules)
docs/               ARCHITECTURE.md, CLAUDE-CODE.md, PLATFORMS.md, TROUBLESHOOTING.md, plans/
.github/workflows/ci.yml       matrix defined, never executed for v0.2.x
README.md, README.tr.md, SECURITY.md, ROADMAP.md, CHANGELOG.md, CONTRIBUTING.md
```

Git: 10 commits before v0.2.1 (2 for v0.1.0, 8 for v0.2.0) plus the v0.2.1
commits; one untracked file `uv.lock` that predates this work and was left
untouched.

## 3. Agent inventory (9)

Source: `providers/claude_code.py:33` (`AGENTS`), models `profiles.py:45,82`.

| Agent | economy | balanced (default) | maximum | Tools | Guard hooks |
|---|---|---|---|---|---|
| nexus-orchestrator | sonnet | **fable** | fable | Agent, Read, Grep, Glob, Bash | `guard-bash orchestrator` (allowlist) |
| nexus-architect | sonnet | opus | opus | Read, Grep, Glob, Write, Edit | `guard-write` |
| nexus-security | sonnet | opus | opus | Read, Grep, Glob | none (no mutating tool) |
| nexus-debugger | sonnet | opus | opus | Read, Grep, Glob, Write, Edit, Bash | `guard-bash writer`, `guard-write` |
| nexus-developer | haiku | sonnet | opus | Read, Grep, Glob, Write, Edit, Bash | `guard-bash writer`, `guard-write` |
| nexus-reviewer | haiku | sonnet | opus | Read, Grep, Glob | none (no mutating tool) |
| nexus-database | haiku | sonnet | opus | Read, Grep, Glob, Write, Edit, Bash | `guard-bash writer`, `guard-write` |
| nexus-researcher | haiku | haiku | opus | Read, Grep, Glob, WebSearch, WebFetch | none |
| nexus-documentation | haiku | haiku | sonnet | Read, Grep, Glob, Write, Edit | `guard-write` |

`custom` profile = `balanced` plus at least one `--model ROLE=MODEL` override.
Orchestrator body gets a mode banner from its configured model
(`orchestrator_mode`, `claude_code.py:229`): *supreme* (Fable), *fallback*
(Opus), *restricted* (anything else).

**Agent-team review result:** nine agents are more than needed. To the CLI,
developer/debugger/database are identical and reviewer/security are identical;
they differ only in prompt and model tier. Recommended smallest effective team:
orchestrator, developer, reviewer, researcher, + debugger; architect and
security optional; fold database into developer. **A Test Engineer/QA agent is
not justified** — running tests is deterministic (`task verify`), and the real
gap (the implementer choosing its own test command) is closed in code. v0.2.1
keeps all nine installed; consolidation is proposed for v0.3.0.

## 4. Skill and command inventory

### Skills (11) — `claude_code.py:105`

| Skill | Role |
|---|---|
| `nexus` | Universal entry point: detect → permission → init → pin test command → hand over to orchestrator (foreground). Carries skill-scoped hooks: `PostToolUse(Agent)` and `Stop` → `agentnexus hook post-agent`; `StopFailure` → `agentnexus hook stop-failure <category>`. |
| `nexus-brain` | Direct hand-over to the orchestrator in an initialised project |
| `nexus-continue` | Resume: detect interrupted tasks, verify before repeating, hand over |
| `nexus-plan`, `nexus-dev`, `nexus-fix`, `nexus-test` | Main-session workflows using the task runtime (no orchestrator; guard hooks do not apply to the main session) |
| `nexus-init`, `nexus-scan`, `nexus-audit`, `nexus-status` | Setup, scan, audit, status |

No skill declares `allowed-tools` (nothing is pre-approved).

### CLI commands

| Command | Purpose |
|---|---|
| `init`, `install`, `uninstall` (`--dry-run`, `--scope user\|project`, `--claude-dir`) | memory and installation |
| `status [--json]`, `doctor [--json]` | both scopes inspected separately; memory health; read-only |
| `detect [--json]` | classify directory: empty / new / existing / initialized |
| `task add\|list\|show\|next\|graph\|start\|move\|heartbeat\|depends\|scope\|verify\|review\|approve\|verify-approval\|packet\|finding\|resolve\|attempt\|gates\|complete\|fail\|reopen\|recover` | task runtime |
| `orchestrator status\|use\|fallback\|restore` | orchestrator model, fallback chain Fable → Opus → Sonnet |
| `models check [--live]` | static validation; optional one-turn live probes |
| `metrics summary\|invocation\|import-session` | local metrics |
| `config show\|test-command` | settings; pin the only command `task verify` may run |
| `memory append progress\|decisions\|test-results --text …` | locked atomic note append |
| `agents-json` | agent definitions as JSON for `claude --agents` |
| `hook post-agent\|subagent-stop\|stop-failure\|guard-bash ROLE\|guard-write` | Claude Code hook handlers |

Exit codes (`cli_tasks.py:36`): 0 ok · 1 error · 2 usage (argparse) · 3 quality
gate failed · 4 correction limit reached · 5 tests failed · 6 file-scope
conflict · 7 model unavailable · 8 not at a safe task boundary.

## 5. Deterministic vs. prompt-dependent behaviour

| Deterministic (code, tested) | Where |
|---|---|
| States and allowed transitions; `completed` only via `complete` | `tasks.py:40` (`TRANSITIONS`), `:798` |
| Dependencies exist, acyclic; cascade blocking | `tasks.py:479` (`refresh`) |
| No two running tasks with overlapping declared scopes | `tasks.py:509` (`start`), `:328` (`parallel_batch`) |
| Rounds: evidence from before a start/attempt/changes-requested is void | `tasks.py:509,768,651`; `gates.py:48` |
| Content fingerprint: evidence older than the files is void | `fingerprint.py:47`; `gates.py:64` |
| Tests gate (executed, exit 0, latest by start time, pinned or same command) | `gates.py:119` |
| Review gate (active task only, objector must re-approve, not written by implementer) | `tasks.py:651`; `gates.py:119` |
| Approval gate (verified Fable/Opus orchestrator, or interactive user) | `gates.py:84`; `approvals.py:138,201` |
| Correction limit; exhausted task reopened only by the user | `tasks.py:607,768,830` |
| Session ownership of active tasks | `tasks.py:584` (`_check_owner`) |
| Interruption detection (stale heartbeat) and evidence-preserving recovery | `tasks.py:360,369,859` |
| Guard rules | `guards.py:194,220,296` |
| Install/uninstall safety, resumable installs | `installer.py:74,208`; `fsutil.py:30` |
| Cross-process lock, atomic writes | `fsutil.py:118,54`; `tasks.py:880,918` |
| Metrics: dedup, isolation by working directory, no content stored | `metrics.py:100,174,223` |

| Prompt-dependent (model judgement; measured live, not guaranteed) |
|---|
| Understanding the request; choosing agents; splitting work; declaring file scopes |
| Whether independent tasks are actually launched in parallel |
| Judging agent output; analysing test failures; choosing the correction agent |
| Whether a plain-language request activates `/nexus` (Claude's choice of skill) |
| Calling the CLI at the right moments — rules apply only to what goes through the CLI |
| Recording honest reviews and findings (they are *reported* evidence) |

## 6. Configured vs. verified runtime models

"Configured" = the `model:` value AgentNexus writes into an agent file.
"Runtime" = what actually ran.

| How the runtime model is obtained | Status |
|---|---|
| `claude -p --output-format json` → keys of `modelUsage` | Observed live: `claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` for aliases `fable/opus/sonnet/haiku` (`models.py:50,82`) |
| Subagent transcript `…/projects/*/<session>/subagents/agent-*.jsonl` → `message.model`; `agent-*.meta.json` → `agentType`, `spawnDepth`, `finished` | Observed live (v0.2.0 run): orchestrator depth 1 on `claude-fable-5-2`; nested developer on `claude-sonnet-5-5`, documentation on `claude-haiku-5-5` |
| Environment of a subagent's Bash | Observed: **no** agent id/type/model variable; only `CLAUDE_CODE_SESSION_ID` |
| Remaining quota | **Not available** to tools (only status-line `rate_limits`). Always reported as unknown (`models.py:26`). |

**Critical approvals** (`tasks.py:651`, `approvals.py:201`) store: `task_id`,
`reviewer` (identity), `configured_model`, `session`, `verified_runtime_model`
(null until verified), `issuer_agent_type`, `issuer_tool_use_id`,
`verification_source` (`claude-code-transcript` or `interactive-tty`),
`verified_at`, `epoch`, `fingerprint`. Verification finds the assistant message
whose Bash/PowerShell tool call is exactly `agentnexus task review <ID>
--reviewer orchestrator --verdict <v>` (parsed positionally, command must start
with `agentnexus`), in this project, ≤ 15 min before and not after the record,
and not already consumed by another record. The gate requires a verified
Fable/Opus-family model and issuer `nexus-orchestrator` or `main-session`.
Unverified → **fails** (never displayed as verified). Opt-out
`quality_gates.require_verified_approval: false` makes the result say "runtime
model NOT verified". Safe alternative: `agentnexus task approve <ID>` — TTY
required, refused inside Claude Code (env vars and process ancestry), task id
must be typed, cancelled if the task changed while displayed.

## 7. Claude Code mechanisms — what was actually tested

All on Claude Code 2.1.332, with throw-away agents, model `haiku`.

| Mechanism | Result |
|---|---|
| Omitting a tool from an agent's `tools` | Agent cannot use it. Only boundary that holds everywhere. |
| `tools: Read, Bash(git status *)` | **Not a restriction** — the agent ran `touch` successfully. |
| `permissionMode: plan` on a subagent | **Ignored** under a permissive parent — the agent wrote files. |
| `PreToolUse` hook in agent definition passed via `--agents` | **Blocks** (exit 2); input has `agent_type`, `agent_id`, `cwd`, `session_id`, `tool_input`. |
| Same hook in a project-level agent file under `claude -p` | **Does not run** (documented: needs workspace trust; `-p` does not count). |
| Same hook in a user-level agent file | **Not tested** (requires a real `~/.claude` install). |
| Skill-scoped `SubagentStop` hook | Registers, **never fires**. `PostToolUse` and `Stop` fire. |
| Isolated `CLAUDE_CONFIG_DIR` | "Not logged in" — a global install cannot be live-tested without the real config dir. |
| `--fallback-model` | Works for the main model and for a subagent whose model is unavailable (v0.2.0 run). Documented not to trigger on usage limits. |
| `StopFailure` hook | Declared from documentation; **could not be triggered** (no real limit available). |

AgentNexus' own guards were then run with real agents via `--agents` on the
v0.2.1 code: reviewer could not create a file; orchestrator ran
`agentnexus task list` but `touch`, `echo > file`, `echo x#; touch f`,
`agentnexus task verify T -- sh -c …` and `agentnexus init --project-dir
../side` were blocked; developer wrote inside its scope only, and writes to
`.AGENTNEXUS/tasks.json`, `.git/hooks/pre-commit` and an out-of-scope path, and
`agentnexus task approve`, were blocked.

## 8. Automated test results

Command: `python -m pytest -q` → **545 passed, 23 skipped** (the 23 are the
live tests). Same result with and without Claude Code environment variables.

| Module | Tests | Covers |
|---|---|---|
| test_guards.py | 137 | tool lists, orchestrator allowlist, writer denylist, write targets, hook process contract |
| test_tasks.py | 84 | state machine, dependencies, scopes, gates, limits, recovery, store/lock |
| test_review_findings.py | 59 | one regression test per confirmed review finding |
| test_universal.py | 53 | detect, global install discovery, isolation, profiles, orchestrator fallback, hooks |
| test_reliability.py | 37 | malformed/missing transcripts, concurrent hooks, redaction, process tree, fallback keeps memory |
| test_approvals.py | 30 | runtime-model verification, interactive approval |
| test_status_doctor.py | 20 | scope-aware status/doctor |
| test_installer.py, test_install_lifecycle.py | 19 + 15 | install safety, upgrade, interruption, nested dirs, Unicode paths |
| test_profiles.py, test_providers.py, test_cli_tasks.py, test_cli.py, test_metrics.py, test_skills.py, test_memory.py | 19+18+17+11+11+8+7 | profiles, rendering, CLI flows, metrics, prompt↔CLI consistency |

`test_skills.py` checks that every `agentnexus …` command and flag mentioned in
any agent or skill prompt exists in the CLI parser.

Existing tests changed in v0.2.1 (none removed): asset counts (already changed
in v0.2.0), and five tests whose expectations encoded weaker behaviour were
rewritten to the stricter rule (user approval must be interactive; orchestrator
approval must be verified; a passing run does not reset the failure bound;
`**/*.py` scope is rejected; review invalidation message).

## 9. Live integration results

**Executed:**

1. v0.2.0 live suite (`tests/live/test_live_claude.py`, 12 tests) — **12 passed**
   on the v0.2.0 code: four models with matching runtime models; unavailable
   model detected (HTTP 404); native fallback of the main model; specialist on
   configured model; `/nexus` in an empty directory with Fable orchestrator and
   nested specialists; natural-language activation; session recovery;
   orchestrator falling back to Opus when its Fable id was unavailable; global
   config fingerprint unchanged. **Not re-run on v0.2.1.** v0.2.1 changed the
   prompts and removed Bash from the reviewer, so these results do not carry
   over automatically.
2. Mechanism experiments and guard probes of section 7 (v0.2.1 code).

**Written but NOT executed** (`tests/live/test_live_scenarios.py`, 11 tests) —
they need the owner's approval for account usage:

| Test | Verifies |
|---|---|
| permission tests ×3 | review agents cannot modify files; orchestrator Bash guard; writer scope/state protection |
| B: existing app with bugs | failure evidence, correction delegation, re-test, completion |
| self-healing limit | attempt budget of 1 is not exceeded; no fake passing evidence; safe stop |
| C: parallel modules; conflicting scopes | independent tasks overlap in time; conflicting tasks never do; dependency order |
| A: new Python app | end-to-end from an empty directory |
| D: interrupted then resumed | process killed mid-run, second session completes without repeating completed work |
| E: two projects | no cross-project memory or metrics |
| F: existing Claude config | user's `CLAUDE.md`, settings, agents, skills byte-identical afterwards |

Per-scenario reporting (agents invoked, verified runtime models, task graph,
files, gates, tokens, duration, cost) is produced by `scenario_report` into the
file named by `AGENTNEXUS_LIVE_REPORT`; a total budget
(`AGENTNEXUS_LIVE_BUDGET`, default 40 USD list-price estimate) skips remaining
tests when exceeded. **No scenario data exists yet.**

**Real user-scope installation:** inspected read-only and dry-run only. The
real `~/.claude` contains 5 custom commands, 3 skills, no agents, a
`settings.json` with hooks; the dry run reports 20 files to create
(`agents/nexus-*.md` ×9, `skills/nexus*/SKILL.md` ×11) plus
`agentnexus/manifest.json`, **no conflicts**, nothing else touched. Not
performed.

## 10. Security findings

Two independent reviews (security/installation/platform;
architecture/concurrency/gates/recovery) were run on the v0.2.1 code by
separate reviewer agents; each finding below was reproduced by the reviewer
with real code and then re-checked against the source before fixing.

### Fixed (all with regression tests in `tests/test_review_findings.py` / `test_guards.py`)

| # | Sev. | Defect | Fix |
|---|---|---|---|
| S1 | critical | Orchestrator allowlist bypass: `echo x#; touch f` — `shlex` treats `#…` as a comment, bash does not | comments disabled in the parser; `$'…'`/`$"…"` rejected (`guards.py:85`) |
| S2/A3 | critical | Approval replay: one genuine Fable approval verified later fake records; task id matched inside `--summary`; an `echo`-ed command counted | 1:1 binding by tool-call id, positional parsing, command must start with `agentnexus`, not after the record (`approvals.py:76,138`) |
| A1 | critical | Evidence not bound to code: stale tests/reviews completed a task after changes; `reopen → start → complete` reused old evidence | rounds + content fingerprint (`tasks.py`, `gates.py:48,64`, `fingerprint.py`) |
| S3/A12 | high | Orchestrator could run arbitrary commands via `agentnexus task verify -- …`, also through a side project (`--project-dir`), and run `install`/`uninstall`/`orchestrator use` | subcommand allowlist, own project only, no `--`, no `cd` (`guards.py:145`) |
| S4 | high | `.AGENTNEXUS/tasks.json`, `.Claude/settings.json`, Unicode variants bypassed the write guard on case-insensitive file systems | NFKC + casefold keys (`guards.py:263`) |
| A2 | high | Interactive user approval forgeable with a pseudo-terminal after clearing env vars | process-ancestry check; guards deny the command to agents; gate message no longer suggests it (`cli_tasks.py:624`). **Residual risk remains — see below.** |
| A4 | high | Default tests gate accepted any command that exits 0 | `config test-command`, `/nexus` pins it, same-command rule when unpinned, `doctor` warning |
| A5 | high | Review counted while task was pending; one reviewer's objection cancelled by another's approval; implementer could write its own review record | `tasks.py:651`, `gates.py:119`, transcript check |
| A6 | high | Zombie session reclaimed a recovered task via `heartbeat`; old session could verify/complete; `move pending` bypassed `--force` | session ownership (`tasks.py:584`) |
| A7 | high | Working task looked "interrupted" after 30 min without explicit heartbeat | every CLI write and guard hooks refresh it (`cli_runtime.py:412`) |
| S5 | medium | `--files '*.md'` silently meant whole project | rejected (`tasks.py:107`) |
| S6 | medium | Write guard fully open when the session cwd is above the project root | root also derived from the target; path-only protections (`guards.py:279`) |
| S7 | medium | `.git/hooks/*` writable | `.git/` protected |
| A8 | medium | Write guard used the union of all sessions' scopes; file-less design/docs tasks claimed the whole project | session filter; memory-only default scope |
| A9 | medium | Correction limit bypassed by `reopen` | exhausted tasks reopened only by the user |
| A10 | medium | "Latest" test run chosen by insertion order; approval recorded after the task changed on screen | start-time ordering; state digest check |
| S9 | low | Adopting a pre-existing identical file contradicted "never deletes what it did not create" | pending-write journal (`manifest.py`, `installer.py:74`) |
| earlier | high | (found by own audit before the reviews) `tools` Bash patterns and `permissionMode` assumed to restrict; interrupted install → conflicts; duplicate metric imports; non-UTF-8 console output | see CHANGELOG 0.2.1 |

### Remaining defects and accepted risks

| # | Sev. | Description |
|---|---|---|
| R1 | high (inherent) | Anything running with the user's file permissions and an unrestricted shell can edit `.agentnexus/tasks.json` or forge transcript files. The CLI rules are not cryptographic. Mitigation: Claude Code's sandbox (session-level, user's decision, not on native Windows). |
| R2 | high | **Writers' Bash is not confined to the task scope.** `guard-write` covers Write/Edit only; the Bash guard for writers is a denylist (`python -c`, scripts pass). |
| R3 | medium | Guard hooks are inactive for project-level agent files in `claude -p`, and unverified for user-level agent files. If `agentnexus` is not on `PATH` the hook fails open. |
| R4 | medium | Interactive approval can still be imitated by a process that detaches from the Claude Code process tree and drives a pseudo-terminal. |
| R5 | medium | Agents in one Claude Code session share a session id: the CLI cannot stop two of them from working on the same task; a second `start` in the same session returns success ("already running"). |
| R6 | medium | Reviews and findings are reported evidence; only "written by the implementer" is detected, and only when transcripts exist. |
| R7 | medium | Fingerprint covers only the declared scope and is skipped for whole-project scopes above 5,000 files / 200 MB. |
| R8 | low | `task depends <ID>` with no arguments clears a pending task's dependencies (planning feature; can reorder work). `move … blocked` releases a scope. |
| R9 | low | `verify.redact` is best effort (misses bare hex secrets, AWS secret keys without a key name). The test command line is stored unmasked. |
| R10 | low | Main-session skills (`nexus-dev`, `nexus-fix`, `nexus-continue`) run the same lifecycle without guard hooks and may record orchestrator approvals as `main-session`. |
| R11 | low | No `fsync` of the directory after rename; a corrupted `tasks.json` blocks task commands until restored (by design: no guessing). |
| R12 | info | Transcript format and `StopFailure` matcher names are not a stable/verified contract; on change, values become "unknown"/hooks stop firing — never wrong numbers. |

## 11. Known limitations

- Quota is unknown; there is no automatic fallback on usage limits. The manual
  procedure is `agentnexus orchestrator fallback` / `restore` at a safe task
  boundary; project memory and completed tasks are untouched (tested).
- Natural-language activation is Claude's choice; `/nexus` is the reliable entry.
- Orchestration quality depends on the models following the prompts.
- The live suite and CI have not been run on the v0.2.1 code.
- `nexus-reviewer`/`nexus-security` cannot run tools such as dependency
  scanners; they must ask the orchestrator/user to run them.

## 12. Platform verification matrix

| Platform | Arch | Deterministic suite | Live tests | Status |
|---|---|---|---|---|
| macOS 27 Apple Silicon | arm64 | executed (Py 3.13.9), all pass | executed on v0.2.0 code | **Verified** |
| macOS Intel | x86-64 | not executed | not executed | CI job defined |
| Ubuntu 22.04 / 24.04 | x86-64 | not executed | not executed | CI jobs defined |
| Ubuntu 24.04 | arm64 | not executed | not executed | CI job defined |
| Debian 12 / 13, Fedora | x86-64 | not executed | not executed | CI container jobs defined |
| Windows Server 2022 / 2025 (Windows 10 / 11 lines) | x86-64 | not executed | not executed | CI jobs defined |
| Windows 11 | arm64 | not executed | not executed | CI job defined |
| WSL2 | — | not executed | not executed | No job; DrvFs locking caveat documented |
| Python 3.10 – 3.12 | — | not executed (declared supported) | — | In CI matrix |

No Docker/Podman was available locally; the repository has not been pushed, so
the workflow never ran. Windows-specific code paths (`msvcrt` locking,
`taskkill`, `.cmd` resolution, PowerShell hook execution) are reviewed but
unexecuted.

## 13. Release blockers

1. CI matrix has never run → only macOS arm64 is verified.
2. Live suite not re-run on v0.2.1; extended scenarios (self-healing, parallel,
   A–F) never run.
3. Real user-scope installation not performed; guard hooks in user-level agent
   files unverified — this is the intended primary deployment.
4. R2 (Bash not scope-confined) must be either accepted and documented
   prominently or mitigated with a recommended sandbox configuration.
5. Not on PyPI; installation is from a checkout (`pipx`/`uv tool install`).

## 14. Recommended v0.3.0 roadmap

1. Run CI and the full live suite; make live pass *rates* (not single runs) the
   acceptance signal for prompt changes.
2. Consolidate agents (section 3).
3. Per-task claim tokens so agents inside one session are distinguishable (R5).
4. Recommended Claude Code sandbox profile + detection in `doctor` (R1, R2).
5. Approval channel an agent cannot drive (R4).
6. Scope check against the actual diff at completion; weakened-test detection;
   "fails before, passes after with the same command" rule for bug fixes.
7. Only after the above: other providers.
