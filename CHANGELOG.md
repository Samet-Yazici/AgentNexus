# Changelog

## 0.2.0 — unreleased — Intelligence Layer, Claude Code native

### Added — Claude Code orchestration

- **`nexus-orchestrator`** subagent (Fable 5.2 in `balanced`/`maximum`,
  Sonnet in `economy`): objectives, strategy, delegation, conflict
  resolution, final approval. It has no Write/Edit tools and is instructed to
  spend Fable only on decisions (delegate exploration to Haiku, batch
  planning, one-message parallel launches).
- **Model hierarchy**: Opus for architect/security/debugger, Sonnet for
  developer/reviewer/database, Haiku for documentation/researcher. `fable`
  alias accepted. New **`custom`** profile (balanced + required overrides).
- **Universal entry point `/nexus`** (one global install serves every
  project): `agentnexus detect` classifies the directory (`empty`, `new`,
  `existing`, `initialized`, any stack), asks before `init`, scans existing
  code before changes, resumes interrupted work, and hands over to the
  orchestrator in the foreground. Its description supports natural-language
  activation.
- **Final-approval gate** for critical tasks: orchestrator (Fable/Opus) or
  user approval required; an approval from a restricted fallback orchestrator
  is rejected.
- **Deterministic fallback**: `agentnexus orchestrator status|use MODEL` —
  switches only the orchestrator file at a safe task boundary, never over user
  edits, optional `--live-check`; mode banner supreme / fallback / restricted.
- **`agentnexus models check [--live]`**: static validation; live one-turn
  probes report the actual runtime model from `modelUsage`. Remaining quota is
  always reported as unknown.
- **Automatic metrics** through skill-scoped hooks (`PostToolUse` on `Agent`
  and `Stop` → `agentnexus hook post-agent`); only finished `nexus-*`
  subagents, nested ones included, only transcripts whose working directory is
  inside the project.
- **Live integration tests** (`tests/live`, `AGENTNEXUS_LIVE=1`).
- `docs/CLAUDE-CODE.md`: verified capability matrix, unsupported features,
  fallback procedure.

### Added — task runtime

- **Task runtime** (`agentnexus task …`, `.agentnexus/tasks.json`): persistent
  ids, priorities, dependencies with cycle rejection, seven states with an
  explicit transition table, automatic blocking on failed dependencies,
  idempotent creation via `--key`, dependency waves (`graph`) and conflict-free
  parallel batches (`next --parallel`).
- **File-conflict prevention:** a task cannot start while a running task's
  declared file scope overlaps its own. Read-only roles never conflict; a
  writing task without a scope conflicts with everything.
- **Quality gates** on `task complete`: executed passing test run newer than
  the last correction, independent approval for significant tasks, no open
  finding at a blocking severity. Configurable under `quality_gates`.
- **Executed verification evidence:** `task verify ID -- <cmd>` runs the
  command (no shell), records exit code, duration, failing test ids
  (pytest, unittest, go, cargo, jest/vitest) and a short output tail.
- **Bounded self-healing:** `task attempt` with a limit (default 3,
  `self_healing.max_attempts`); exceeding it fails the task and blocks its
  dependants. Consecutive failing runs are bounded too.
- **Session recovery:** session id (`$AGENTNEXUS_SESSION`,
  `$CLAUDE_CODE_SESSION_ID`, `--session`) and heartbeat on active tasks;
  `task recover` reports interrupted tasks and `--apply` returns them to
  `pending` with evidence, findings and attempts preserved. Completed tasks
  cannot be restarted.
- **Metrics** (`agentnexus metrics`, `.agentnexus/metrics.jsonl`):
  verification and task events, task durations from state history, configured
  models from the manifest, and actual runtime models and token usage imported
  from Claude Code subagent transcripts (`import-session`, de-duplicated per
  message, no content stored). Unavailable values are reported as unavailable.
- **`nexus-brain` skill:** central orchestrator — request analysis, minimal
  agent selection, task graph, parallel execution, result validation, gates,
  bounded self-healing.
- `memory/task-board.md`, a generated human-readable view of the task graph.
- `--json` for `doctor`; `--json` on all read-only `task` commands.
- Cross-process lock and atomic writes for `tasks.json`.

### Changed

- **`status` and `doctor` inspect the user and project scopes separately**
  (previously a project-scope installation was reported as "not installed").
  They list installed agents and skills, missing and user-modified managed
  files, the effective scope (project wins in Claude Code) and project-memory
  health (config, runtime settings, task store, interrupted tasks, metrics).
  `status --json` keeps the previous top-level fields, now describing the
  effective installation, and adds `installations` and `effective_scope`.
- `nexus-continue` now detects interrupted tasks, verifies existing work before
  repeating it and never restarts completed tasks. `nexus-dev`, `nexus-fix`,
  `nexus-test`, `nexus-plan` and `nexus-status` use the task runtime when the
  `agentnexus` command is available and say so when it is not.
- 20 managed files (9 agents + 11 skills) instead of 17. Existing tests were
  kept; only their asset counts were updated (17→20, 8→9 agents, 9→11 skills).

### Fixed (independent review and live testing)

- Tests gate could be passed with any command (`task verify -- true`): new
  `quality_gates.test_command`; without it the gate says the command was not
  checked.
- Reviews and approvals given before a later correction no longer count;
  reviewer names are limited to `reviewer`, `security`, `user`.
- The correction budget was consumed by reproduction runs; it is now a single
  attempt counter, plus a bound on failing runs without recorded attempts.
- A task active in another *live* session was reported as interrupted and
  could be taken over; now only stale heartbeats count, others need `--force`.
- Stale-lock deletion race: replaced by OS-level `flock`/`msvcrt` locking.
- Completed tasks' dependencies could be edited; failed tasks could return to
  pending without a reason; blocking did not cascade; wrong field types in a
  hand-edited `tasks.json` were accepted; `next_id` could collide.
- Case-insensitive file systems: scope overlap now compares case-insensitively.
- `task verify` resolves the executable to a full path (Windows `.cmd`) and
  relative scripts against the project directory; `task verify ID
  --project-dir X -- cmd` no longer swallows options.
- Conflict exit code moved from 2 (argparse usage error) to 6.
- `skills/nexus` was outside the managed namespace (doctor FAIL, uninstall
  left it behind).
- Skill-scoped `SubagentStop` hooks register but do not fire in Claude Code
  2.1.332 (verified); `/nexus` uses `PostToolUse` + `Stop` instead. The
  orchestrator was launched in the background by default, so the hook ran
  before any subagent finished; `/nexus` now invokes it in the foreground.

### Verification record

- Deterministic suite: 253 passed (12 live tests skipped without
  `AGENTNEXUS_LIVE=1`), including the 71 tests from v0.1.0.
- Live suite on Claude Code 2.1.332, 2026-11-27: **12 passed** (5 min 10 s):
  four models available with matching runtime models
  (`claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`,
  `claude-haiku-5-5`); unavailable model detected (HTTP 404); native
  `--fallback-model` switched the main model; specialist ran on its configured
  model; `/nexus` in an empty directory → Fable orchestrator (depth 1) →
  nested Sonnet developer and Haiku documentation (depth 2), executed test
  evidence, hook-imported metrics; natural-language activation without
  `/nexus`; session recovery without repeating completed work; Fable
  unavailable → orchestrator subagent ran on Opus via the native chain. Global
  configuration fingerprint unchanged in every test.

### Security

- Skills deliberately declare no `allowed-tools`: `task verify` runs a
  command, so pre-approving `agentnexus` would bypass Claude Code's permission
  prompt for arbitrary commands.

## 0.1.0 — unreleased

- CLI: `init`, `install`, `uninstall`, `doctor`, `status`.
- Claude Code provider: 8 specialist agents, 9 `nexus-*` skills.
- Per-project memory in `.agentnexus/`.
- Economy, balanced and maximum model profiles with per-role overrides.
- Manifest-based, idempotent install and uninstall with dry-run and
  preservation of user edits.
