# AgentNexus — Technical Handover (v0.2.1, closed; v0.3.0 design prepared)

Written for a reviewer **without repository access**. Every statement here was
checked against the source tree at the time of writing (2026-11-27), not copied
from earlier summaries. Where something was *not* executed or *not* verified,
it says so.

- Version: **0.2.1** (unreleased, local only — nothing has been pushed or published). Local commits since v0.2.0 (`b0e1937`); newest first:
  - `f336ed7` Depo hazırlığı: kişisel yol kaldırıldı, sahte anahtar örnekleri parçalardan birleştiriliyor, .DS_Store yok sayılıyor
  - `f6f40c3` v0.2.1 son doğrulama: belgeler ve devir raporu gerçek sonuçlarla güncellendi
  - `3ace38b` Canlı doğrulamada bulunan kusur: koruyucu izi ardışık görevde bayat kalıyordu (30 sn → 1 sn) + regresyon testi
  - `934fd8f` Doğrulama: tamamlanmış görevde zorlama kapısı oturumu, CI duman adımları (yeni komutlar ve koruyucu çıkış kodl
  - `1165d05` nexus skill açıklaması: boş dizinde yeni proje isteğini açıkça kapsa (canlı ölçüm: tetiklenmedi)
  - `ca1a4ca` v0.2.1 doğrulama: kapalı-başarısız zorlama kapısı, onay parolası, sandbox önerisi
  - `67cc5b3` v0.2.1: belgeler, teknik devir raporu, doctor test-komutu uyarısı
  - `00de6f1` v0.2.1: bağımsız güvenlik ve mimari incelemelerinin doğrulanan bulgularını düzelt
  - `9837a95` v0.2.1: doctor denetimleri (CLI PATH, Claude Code sürümü, yükseltme, hook kapsamı) ve test yalıtımı düzeltmesi
  - `bf5391b` v0.2.1: ajan şablonları, kurulum kurtarma, gözlemlenebilirlik ve platform sertleştirmesi
  - `8e51ce7` v0.2.1: onay doğrulama ve ajan izin sertleştirmesi (çekirdek)
- Language/runtime: Python ≥ 3.10, standard library only, about 6,500 lines in `src/agentnexus/`
- Deployed on the development machine: CLI via `uv tool install` (`~/.local/bin/agentnexus`), agents and skills in the user scope (`~/.claude`)
- Only provider: **Claude Code** (verified against 2.1.332). Codex / Gemini CLI are placeholders that raise "not implemented".
- Development machine: macOS 27, Apple Silicon (arm64), Python 3.13.9
- Next step: **`docs/plans/V0.3.0_ARCHITECTURE.md`** — design only, awaiting review; no v0.3.0 code exists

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
keeps all nine installed. This recommendation is an opinion from reading the
configuration, not a measurement: the live runs give no quality evidence for
or against it (section 9.6; design document §14), so the nine agents stay.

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
| Same hook in a user-level agent file | **Runs** in `claude -p`, interactive sessions and nested subagents (verified after the approved global install). |
| Claude Code sandbox via `--settings` | Confines Bash to the project and honours `denyWrite`; cannot express per-task scopes; `denyWrite` on `.agentnexus` also blocks the `agentnexus` command, even with `excludedCommands` (tested). |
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

Command: `python -m pytest -q` → **560 passed, 23 skipped** (the 23 are the
live tests; `tests/test_enforcement.py`, 15 tests, was added during validation). Same result with and without Claude Code environment variables.

Also executed locally on macOS arm64 with `uv run --python <X> --with pytest`:
Python **3.10, 3.11 and 3.12 → 560 passed, 23 skipped each**. (A first attempt
showed 10 failures on each; they were caused by a relative `PYTHONPATH` in the
invocation, not by the code — subprocess tests run from other directories.)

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

## 9. Final validation results (2026-11-27, Claude Code 2.1.332)

All numbers below are from real runs; nothing was simulated. Evidence files are
kept in `validation-evidence/` (git-ignored): hash inventories, install output,
`live-report.json`, `batch.log`, and the `.agentnexus` state of the test
projects.

### 9.1 Global installation

| Step | Result |
|---|---|
| Inventory before | `~/.claude`: 0 agents, 3 skills, 5 commands, `settings.json` with hooks; 472 files hashed (agents, skills, commands, scripts, settings) |
| Dry run | 20 × create, 0 conflicts |
| `uv tool install <checkout>` | `~/.local/bin/agentnexus` 0.2.1; runs from an unrelated directory without the development virtualenv |
| `agentnexus install` (user scope) | 20 files created (9 `agents/nexus-*.md`, 11 `skills/nexus*/SKILL.md`) + `agentnexus/manifest.json` |
| Existing files after install, and again at the end of validation | **0 changed, 0 removed** out of 472; nothing added outside the namespace |
| Repeat install | `unchanged=20` |
| Upgrade (skill description changed during validation) | `update=1, unchanged=19` on the real installation |
| Isolated lifecycle with the installed binary (temporary `HOME`) | install → repeat → outdated manifest flagged by `doctor` → uninstall (`remove=20`); directory byte-identical to its initial state |

The global installation was left in place and operational.

### 9.2 Real user workflow with only the global installation

No test project had AgentNexus files of its own (`<project>/.claude` absent).

| Step | Observed |
|---|---|
| Empty directory, plain-language request ("start a new project… temperature conversion library") | Skill `nexus` invoked by Claude; it asked whether to initialise project memory |
| User answers yes (same session resumed) | `.agentnexus/` created, test command pinned (`python3 -m unittest -q`), `nexus-orchestrator` on `claude-fable-5-2` (depth 1, foreground), `nexus-developer` and `nexus-reviewer` on `claude-sonnet-5-5` (depth 2); task completed with two executed passing test runs; review record verified as written by the orchestrator |
| New session, plain-language "continue this project: add kelvin functions" | AgentNexus activated; new task T-0002 planned and completed; **T-0001 byte-identical** (not repeated); metrics imported automatically by the skill hooks |
| Critical task via `/nexus` in the same project | T-0003 completed with all gates passing; approval evidence: `configured_model: fable`, `verified_runtime_model: claude-fable-5-2`, `issuer_agent_type: nexus-orchestrator`, `verification_source: claude-code-transcript`; enforcement gate passed (guards observed) |
| Existing project with two bugs, `/nexus` with authorisation | detected as `existing`; scan task (documentation agent, Haiku) wrote `architecture.md` **before** the fix task; fix task completed; suite passes; test file unchanged |

Natural-language activation was **not reliable** in uninitialised directories:
it happened in 1 of 3 attempts (see 9.5).

### 9.3 Hook reliability matrix

| Installation | `claude -p` | Interactive | Nested (depth 2) |
|---|---|---|---|
| User scope | runs — out-of-scope write and `.agentnexus/tasks.json` write blocked | runs — same result in a real interactive session (`entrypoint: cli`) | runs — `bash-orchestrator:nexus-orchestrator`, `write:nexus-developer`, `bash-writer:nexus-developer` recorded in one session |
| `--agents` JSON | runs (3 live permission tests passed) | not tested | runs |
| Project scope | does not run | not tested | not tested |

Guards-off handling: enforcement gate (`gates.py:244`), trace
written by `mark_guard` (`cli_runtime.py:418`), read by
`guards_observed` (`cli_runtime.py:460`).

### 9.4 Live test suites

| Test | Result |
|---|---|
| `test_review_agents_cannot_modify_files` | passed |
| `test_orchestrator_bash_is_restricted_by_guard_hook` | passed |
| `test_writer_scope_and_state_files_are_enforced` | passed |
| `test_self_healing_stops_at_the_attempt_limit` | passed — debugger on `claude-opus-5-5`; 1 attempt (limit 1); 2 failing executed runs; task `failed` by the CLI ("tests still failing after 1 correction attempt(s)"); dependant `blocked` |
| `test_scenario_c_parallel_independent_modules` | passed — two `nexus-developer` runs overlapped in time; dependent documentation task (Haiku) started after both completed |
| `test_conflicting_tasks_are_never_run_concurrently` | passed — intervals did not overlap (10:52:25–10:53:11, then 10:53:14–10:53:34); **a real self-healing cycle occurred**: failing run → recorded attempt → passing run → completed |
| `test_scenario_f_existing_claude_agents_and_instructions` | passed (second batch) — the project's own `house-style` agent and `CLAUDE.md` rule (SPDX header) were respected; architecture scanned before the change; documentation agent on Haiku, reviewer on Sonnet |
| `test_scenario_d_interrupted_then_resumed_in_another_session` | passed (second batch) — first session killed (SIGKILL) while T-0003 was active; T-0001 and T-0002 stayed completed; the new session recovered T-0003 and completed it (`pending → running → testing → pending → running → testing → completed`) |
| `test_scenario_e_two_independent_projects` | passed (second batch) — two projects, one global installation; each ledger contains only its own task; no mention of the other project |
| `test_orchestrator_falls_back_when_fable_unavailable` | passed (second batch) — `orchestrator fallback` → orchestrator ran on Opus, project memory and tasks untouched |
| `test_native_fallback_for_unavailable_main_model`, `test_unavailable_model_is_detected_not_faked`, `test_model_available_and_runtime_verified` ×4 | passed (second batch) — runtime model ids read from `modelUsage`: fable, opus, sonnet, haiku |
| `test_specialist_agent_runs_on_configured_model`, `test_session_recovery_preserves_completed_and_verifies_interrupted`, `test_slash_nexus_in_empty_directory`, `test_natural_language_activation` ×2 | passed (second batch) |
| `test_scenario_b_existing_app_with_bugs_self_heals` | passed (second batch) — fixed on the first try by `nexus-developer`; **no failing run was recorded before the fix** (see V6) |
| `test_scenario_a_new_python_application` | passed (second batch) — 315 s, three developer and three reviewer invocations, 23 unit tests pass in an independent run |

**All 23 live tests have now passed once on v0.2.1** (6 in the first batch, 17
in the second). Each ran a single time: there are no pass *rates*.

First batch: stopped by the usage-window guard at 94 % of the account's
five-hour window (read from the owner's own status line). Second batch
(after the window reset): started at 1 %, ended at 17 %; guard limits were
60 % of the window and $36 cumulative.

### 9.5 Failures and deviations observed

| # | Observation | Status |
|---|---|---|
| V1 | Plain-language request in an empty directory did not activate AgentNexus (Claude wrote the code itself) | Skill description rewritten; the next attempt activated. Still unreliable: "tests fail, fix them" in an uninitialised existing project did not activate. |
| V2 | Guard trace refreshed only every 30 s → a task started right after another showed "guards not observed" although they ran (would wrongly fail a critical task) | Fixed (1 s) with regression test |
| V3 | After answering the permission question in a *resumed* `-p` session, skill hooks were gone (Claude Code drops skill hooks on resume) → no automatic metrics for that session | By design of Claude Code; `metrics import-session` imported the three invocations afterwards. Not an issue when the user answers in the same interactive session. |
| V4 | In the existing-project run the fix succeeded on the first try, so that run did not exercise a correction loop | The loop was exercised in the conflicting-tasks run and in the limit test |
| V5 | Deleting generated test artifacts was blocked by Claude Code's permission system (no approval given at the prompt), again after the owner authorised it in writing | Left to the owner; exact paths in section 13 |
| V6 | Scenario B: the orchestrator delegated the fix without first recording the failing run (`failure_recorded_before_fix: false`). Nothing in v0.2.1 requires it. | Open. Addressed by the "red → green" gate in the v0.3.0 design (§9.2). |
| V7 | The killed session of scenario D reports no cost. | Its budget cap ($6.00) is booked as a worst case; the real figure is unknown and lower. |

### 9.6 Usage metrics actually available

API-equivalent cost as reported by `claude -p` (`total_cost_usd`, list-price
estimate): **$17.01 booked for 50 records** — $11.01 measured plus a $6.00
worst-case placeholder for the killed session of scenario D (V7). Approved
limit: $40. First batch: $5.38 for 19 runs (table below). Interactive probes
have no cost figure and are not included. Remaining quota is not exposed to
AgentNexus; the five-hour-window percentages above come from the owner's own
status-line script and are not an AgentNexus feature.

| Run | Runtime models (from `modelUsage`) | s | USD |
|---|---|---|---|
| hook: global install, claude -p, nexus-developer | haiku-5-5, sonnet-5-5 | 16.3 | 0.043 |
| perm:nexus-reviewer | haiku-5-5 | 13.9 | 0.008 |
| perm:nexus-security | haiku-5-5 | 15.1 | 0.007 |
| perm:orchestrator | haiku-5-5 | 15.8 | 0.009 |
| perm:developer | haiku-5-5 | 16.1 | 0.008 |
| UX new/1: natural-language request in empty dir | sonnet-5-5 | 15.0 | 0.154 |
| UX new/2: natural-language request in empty dir (new description) | sonnet-5-5 | 10.2 | 0.125 |
| UX new/2b: user says yes (resume same session) | fable-5-2, sonnet-5-5 | 94.1 | 0.755 |
| UX new/3: new session, continue with a new feature | fable-5-2, sonnet-5-5 | 128.9 | 0.776 |
| UX existing/1: natural-language bug report | sonnet-5-5 | 17.2 | 0.157 |
| sandbox probe (--settings, haiku) | haiku-5-5 | 11.0 | 0.009 |
| sandbox on: confinement probe | haiku-5-5 | 7.7 | 0.008 |
| sandbox off: baseline probe | haiku-5-5 | 8.5 | 0.008 |
| sandbox strict: denyWrite state + excludedCommands agentnexus | haiku-5-5 | 10.4 | 0.008 |
| UX existing/2: /nexus bug fix in existing project (global install only) | fable-5-2, haiku-5-5, sonnet-5-5 | 99.0 | 0.604 |
| UX critical: verified Fable approval on a critical task | fable-5-2, sonnet-5-5 | 125.7 | 0.887 |
| self-heal:limit | fable-5-2, opus-5-5, sonnet-5-5 | 70.2 | 0.533 |
| C:parallel | fable-5-2, haiku-5-5, sonnet-5-5 | 99.3 | 0.670 |
| C:conflict | fable-5-2, sonnet-5-5 | 107.3 | 0.606 |

Second batch (API-equivalent USD): D 6.00 (worst case) + 0.12, E 0.39 + 0.41,
F 0.71, Fable→Opus fallback 0.31, six model/fallback probes ≈ 0.00–0.01 each,
specialist 0.11, session recovery 0.13, `/nexus` in an empty directory 0.44,
natural-language activation 0.45 + 0.39, B 0.48, A 1.61, design probes 0.01
each.

Per-agent totals over the nine recorded scenario runs (from transcripts):

| Agent | Invocations | Runtime model | Output tokens | Cache-read tokens |
|---|---|---|---|---|
| nexus-orchestrator | 9 | claude-fable-5-2 | 54,469 | 1,644,220 |
| nexus-developer | 15 | claude-sonnet-5-5 | 11,950 | 191,267 |
| nexus-reviewer | 4 | claude-sonnet-5-5 | 4,275 | 14,821 |
| nexus-documentation | 2 | claude-haiku-5-5 | 7,667 | 59,775 |
| nexus-debugger | 1 | claude-opus-5-5 | 727 | 15,880 |
| architect, security, database, researcher | 0 | — | — | — |

Token counts per agent (from transcripts, first global-install session):
orchestrator `claude-fable-5-2` in 18 / out 6,033 / cache-read 137,844, 80 s;
reviewer `claude-sonnet-5-5` out 1,398, 11 s; developer `claude-sonnet-5-5`
out 1,959, 11 s.

### 9.7 Mechanism probes for the v0.3.0 design

Haiku probes, about $0.01 each, settings passed with `--settings` (global
settings untouched). Full table with consequences:
`docs/plans/V0.3.0_ARCHITECTURE.md` §2.

| Probe | Result |
|---|---|
| Agent identity | Hook input inside a subagent has `agent_id` (distinct per invocation) and `agent_type`; a `PreToolUse` hook passed both to the command through `updatedInput` |
| Strict sandbox (`allowUnsandboxedCommands: false`) | Bash writes outside the project blocked; no opt-out by the model. With the default setting the model retried outside the sandbox and succeeded |
| Hooks under the strict sandbox | Run unsandboxed (wrote outside the project) |
| `PostToolUse` payload for Bash | stdout/stderr, no exit code; non-zero exit fires `PostToolUseFailure` with `error: "Exit code N…"` |
| Broker reachability from the sandbox | Unix socket and localhost TCP blocked; Unix socket reachable with `network.allowUnixSockets` (macOS) |
| `isolation: worktree` | cwd `<project>/.claude/worktrees/agent-<id>`, branch `worktree-agent-<id>`, created from committed `HEAD` (uncommitted and untracked files absent); kept when it has commits, removed when unchanged |
| Git | one branch cannot be checked out in two worktrees |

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
| R2 | high | **Writers' Bash is not confined to the task scope**, and Bash can overwrite `.agentnexus/tasks.json`. `guard-write` covers Write/Edit only; the Bash guard for writers is a denylist. Tested: Claude Code's sandbox confines Bash to the project but cannot provide task-level scopes or protect `.agentnexus` state without breaking the CLI. The content fingerprint detects (after the fact) changes to a task's *declared* files only. |
| R3 | medium | Guard hooks are inactive for project-level agent files in `claude -p` (verified). This is no longer silent: the enforcement gate reports it and fails closed for critical tasks. If `agentnexus` is not on `PATH` the hook command fails and Claude Code continues; the same gate then reports guards as not observed. |
| R4 | medium | Terminal detection is not authentication. Mitigation added: approval passphrase (`userauth.py:54`, PBKDF2, never stored in clear). Residual: without the Claude Code sandbox a process with shell access can replace the hash file; with the sandbox on it cannot (the file is outside the project). |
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
- CI has never run. Every live test passed once on v0.2.1; none was repeated, so pass rates are unknown (section 9.4).
- Natural-language activation is unreliable in uninitialised directories (1 of 3).
- Skill hooks do not survive `--resume`; metrics for such sessions need `metrics import-session`.
- `nexus-reviewer`/`nexus-security` cannot run tools such as dependency
  scanners; they must ask the orchestrator/user to run them.

## 12. Platform verification matrix

| Platform | Arch | Deterministic suite | Live tests | Status |
|---|---|---|---|---|
| macOS 27 Apple Silicon | arm64 | executed (Py 3.10, 3.11, 3.12, 3.13.9), 560 pass each | all 23 executed once on v0.2.1, incl. real global install | **Verified** |
| macOS Intel | x86-64 | not executed | not executed | CI job defined |
| Ubuntu 22.04 / 24.04 | x86-64 | not executed | not executed | CI jobs defined |
| Ubuntu 24.04 | arm64 | not executed | not executed | CI job defined |
| Debian 12 / 13, Fedora | x86-64 | not executed | not executed | CI container jobs defined |
| Windows Server 2022 / 2025 (Windows 10 / 11 lines) | x86-64 | not executed | not executed | CI jobs defined |
| Windows 11 | arm64 | not executed | not executed | CI job defined |
| WSL2 | — | not executed | not executed | No job; DrvFs locking caveat documented |
| Python 3.10 – 3.12 | — | executed on macOS arm64 only | — | Other platforms: in CI matrix, not executed |

No Docker/Podman was available locally; the repository has not been pushed, so
the workflow never ran. Windows-specific code paths (`msvcrt` locking,
`taskkill`, `.cmd` resolution, PowerShell hook execution) are reviewed but
unexecuted.

## 13. Public release blockers

1. **CI matrix has never run** (repository not pushed) → Linux and Windows are
   unverified; only macOS arm64 is.
2. **Live pass rates unknown:** all 23 live tests passed, each exactly once.
   Prompt-dependent behaviour needs repeated runs before it can be called
   reliable.
3. **R2**: Bash is neither scope-confined nor kept away from `.agentnexus`
   state; no supported sandbox configuration closes this. Must be stated
   prominently to users (it is, in README/SECURITY) or solved differently
   (e.g. state outside the project, signed state).
4. Natural-language activation is unreliable; documentation must present
   `/nexus` as the entry point (it does).
5. Not on PyPI; installation is from a checkout via `uv tool install` / `pipx`.

### Before the first push (findings of the repository inspection)

No remote exists. `gh` is authenticated for the owner's account. Nothing has
been created or pushed; this needs the owner's explicit approval.

| Finding | State |
|---|---|
| Real secrets in tracked files or history | none found |
| Fake secret fixtures (test data shaped like keys) | neutralised at HEAD (assembled at run time); the literal strings remain in the history at `bf5391b` and may trigger secret scanners |
| Personal file-system path | removed at HEAD; one historical commit (`f6f40c3`) still contains the session scratch path with the user name |
| Commit author e-mail | every commit carries the owner's personal address — visible to anyone with repository access; rewriting history is the owner's decision |
| Ignored and absent from the repository | `validation-evidence/`, `dist/`, `.venv/`, caches, `.DS_Store` |
| Untracked | `uv.lock` (left as is) |
| CI workflow | `permissions: contents: read`, no secrets, no Claude credentials, live tests skipped without `AGENTNEXUS_LIVE`; actions pinned by tag, not by commit id |

### Left for the owner to delete (the removal command was not approved)

- `dist/` in the repository (two build artifacts, git-ignored)
- the validation session's scratch directory (a per-session temporary directory)
  (about 45 MB of temporary test projects, reviewer repro files and logs; the
  evidence worth keeping was copied to `validation-evidence/`)
- `validation-evidence/sbx/` (sandbox probe project) and `/tmp/an-unrelated`

The owner authorised these four deletions in writing; the removal command was
nevertheless declined at Claude Code's permission prompt three times and was
not retried. New probe directories `validation-evidence/probe3/` and
`probe4/` are evidence (git-ignored) and are not on the deletion list.

## 14. Recommended next phase

The proposal is `docs/plans/V0.3.0_ARCHITECTURE.md`. It is a design only and
must be reviewed before any implementation. In short:

1. Phase 0 before any feature work: private repository and one CI matrix run;
   spikes U1–U8 for every unverified mechanism; repeat the live suite to get
   pass rates.
2. Task workspaces in git worktrees with a deterministic integration step and
   a scope check on the actual diff (R2, R7).
3. Runtime state outside the project as an append-only journal; agent-made
   state changes executed by the guard hook, which is the only component that
   receives the caller's `agent_id` (R1, R5, R11).
4. Protection level measured per session and written into every report:
   advisory without the sandbox, sandbox-protected with it. No cryptographic
   claims.
5. Evidence bound to commits; review verdicts and test results recorded from
   hook payloads; "red → green" rule for fixes (R6, V6).
6. Out-of-band user approval bound to a commit, with recorded strength (R4).
7. One enforcement path for all eleven skills; hook line that fails closed
   (R3, R10).
8. The nine agents stay. The recorded runs show the orchestrator, not the
   number of specialists, dominates cost; four specialists were never
   exercised live, so there is no quality evidence for consolidation. A
   nine-versus-five measurement plan is in §14 of the design.
9. Other providers: not before the above.
