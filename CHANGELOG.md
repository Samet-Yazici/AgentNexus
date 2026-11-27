# Changelog

## 0.2.0 — unreleased — Intelligence Layer

### Added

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
- 18 managed files (8 agents + 10 skills) instead of 17.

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
