# AgentNexus

[Türkçe](README.tr.md)

AgentNexus is an open-source, cross-platform orchestration layer for AI coding
tools. It installs a team of **specialist agents**, a set of **workflow skills**
and a **per-project memory** — and, since v0.2.0, a **deterministic task
runtime** that enforces dependencies, file-conflict prevention, quality gates,
bounded self-healing and session recovery.

> **Status: v0.2.1 (alpha).** **Claude Code is the primary provider** and the
> only implemented one; Codex and Gemini CLI wait until the Claude Code
> integration is stable and verified (selecting them returns a clear "not
> implemented" error). See [docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md) for the
> verified capability matrix.

**Install once, use everywhere:**

```bash
pipx install .            # from a checkout; not on PyPI yet
agentnexus install        # once, into ~/.claude
cd any/project && claude  # then: /nexus add OAuth login with tests
```

`/nexus` detects whether the directory is empty, a new project, an existing
codebase or an AgentNexus project; asks before creating project memory; scans
existing code before changing it; and hands the request to a **Fable 5.2
orchestrator** that delegates to Opus/Sonnet/Haiku specialists, validates their
work through quality gates and records everything in `.agentnexus/`.

## What is enforced vs. what is prompted

AgentNexus is a CLI; it does not call models itself. Claude Code runs the
agents, guided by AgentNexus skills. The skills call the `agentnexus task`
commands, and those commands enforce rules in code:

| Enforced deterministically by `agentnexus` | Guided by skill prompts |
|---|---|
| Task ids, states and allowed transitions | Understanding the request |
| Dependency validation, cycle rejection, auto-blocking | Choosing which agents to use |
| No two running tasks with overlapping file scopes | Splitting work and declaring file scopes |
| No duplicate start of a completed / running task | Judging whether an agent's output is correct |
| Completion only when quality gates pass | Analysing test failures |
| Correction-attempt limit (default 3) | Writing progress notes |
| Interruption detection and evidence-preserving recovery | Calling the CLI at the right moments |

If the model skips the CLI, the deterministic rules cannot apply. The skills
say so and fall back to a clearly reported degraded mode when the `agentnexus`
command is unavailable.

## What you get

**8 specialist agents** (installed as `nexus-<role>`):

**1 orchestrator + 8 specialist agents** (model shown for the default
`balanced` profile):

| Agent | Model | Purpose | Tools |
|-------|-------|---------|-------|
| `nexus-orchestrator` | Fable | objectives, strategy, delegation, conflict resolution, final approval — never codes | Agent, Read, Grep, Glob, Bash (allowlisted by a guard hook) |
| `nexus-architect` | Opus | technical lead: design, trade-offs, task breakdown | Read, Grep, Glob, Write, Edit |
| `nexus-security` | Opus | security audit — read-only **by tool restriction** | Read, Grep, Glob |
| `nexus-debugger` | Opus | reproduce → root cause → minimal fix | + Write, Edit, Bash |
| `nexus-developer` | Sonnet | implement planned tasks with tests | + Write, Edit, Bash |
| `nexus-reviewer` | Sonnet | correctness and quality review — read-only **by tool restriction** | Read, Grep, Glob |
| `nexus-database` | Sonnet | schemas, migrations, queries | + Write, Edit, Bash |
| `nexus-researcher` | Haiku | locating code, routine research | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-documentation` | Haiku | docs, memory upkeep, status reports | Read, Grep, Glob, Write, Edit |

Agents that can write or run commands carry `PreToolUse` guard hooks (destructive commands, state files,
declared file scope); see [Permission boundaries](docs/CLAUDE-CODE.md#permission-boundaries-what-actually-enforces-what)
for exactly where Claude Code runs them.

**11 skills:** `nexus` (universal entry point), `nexus-brain` (direct
hand-over to the orchestrator), `nexus-init`, `nexus-scan`, `nexus-plan`,
`nexus-dev`, `nexus-fix`, `nexus-test`, `nexus-audit`, `nexus-continue`,
`nexus-status`.

**Project memory** in `.agentnexus/`:

| File | Content |
|---|---|
| `config.json` | profile, model overrides, gate / healing / recovery settings |
| `tasks.json` | task graph (managed by `agentnexus task`; do not edit by hand) |
| `metrics.jsonl` | local event log (verifications, task events, agent invocations) |
| `memory/*.md` | `architecture`, `decisions`, `progress`, `tasks`, `test-results` — plain Markdown |
| `memory/task-board.md` | human-readable view of `tasks.json`, regenerated on every change |

## Requirements

- Python 3.10+, no runtime dependencies
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (only needed to
  *use* the agents; installing works without it). The `agentnexus` command must
  be on `PATH` inside Claude Code for the skills to use the task runtime.

## Install

From a local checkout (AgentNexus is not published to PyPI yet):

```bash
python -m pip install .
# or, isolated:
pipx install .
```

## Quick start

```bash
cd your-project
agentnexus init                      # create .agentnexus/ memory (never overwrites)
agentnexus install --dry-run         # preview what would be written
agentnexus install                   # install agents + skills into ~/.claude
agentnexus install --scope project   # ...or into <project>/.claude
agentnexus status                    # both scopes, task counts, memory health
agentnexus doctor                    # environment and integrity checks
```

Then, inside Claude Code: `/nexus add OAuth login with tests` (or describe the
work in plain language), `/nexus-continue` in a later session, or the
individual skills `/nexus-scan`, `/nexus-plan`, `/nexus-dev`, `/nexus-test`.
For a whole session driven by the orchestrator: `claude --agent
nexus-orchestrator` (spends Fable on every turn — usually not what you want).

## Commands

| Command | Description |
|---------|-------------|
| `init [--profile P] [--dry-run]` | Create `.agentnexus/config.json` and memory files. Existing files are kept. |
| `install [--profile P] [--model ROLE=MODEL]... [--dry-run]` | Install agents and skills. Exit 2 if any file was skipped due to a conflict. |
| `uninstall [--dry-run]` | Remove unmodified files listed in the manifest. |
| `status [--json]` | User **and** project installations (agents, skills, missing/modified files), effective scope, memory health. |
| `doctor [--no-detect] [--json]` | Python, Claude Code, both installation scopes, manifest integrity, config, task store, interrupted tasks. Exit 1 on failure. |
| `detect [--json]` | Classify a directory: `empty`, `new`, `existing`, `initialized`; report user Claude config that will be preserved. Read-only. |
| `orchestrator status\|fallback\|restore\|use MODEL` | Configured orchestrator model and mode per scope, quota (unknown), recorded API failures; step down Fable → Opus → Sonnet or back, only at a safe task boundary. |
| `models check [--live]` | Validate configured models; `--live` probes each with a one-turn request and reports the actual runtime model (uses quota). |
| `hook …` | Handlers called by Claude Code hooks: `post-agent`, `stop-failure` (observe, always exit 0); `guard-bash`, `guard-write` (exit 2 blocks a tool call). |
| `agents-json` | Print the agent definitions for `claude --agents '…'` (keeps guard hooks active in `claude -p`). |
| `approval status\|set-passphrase\|clear` | Approval passphrase: a knowledge factor for `task approve` (terminal presence alone is not authentication). |
| `sandbox-settings` | Print a Claude Code sandbox profile for `claude --settings "$(agentnexus sandbox-settings)"`; never written to your settings. |
| `config show\|test-command` | Show settings; pin the only command `task verify` may run: `agentnexus config test-command -- pytest -q`. |
| `memory append NOTE --text …` | Locked, atomic dated append to `progress`, `decisions` or `test-results`. |
| `task …` | Task graph, gates, self-healing and recovery (below). |
| `metrics summary\|invocation\|import-session` | Local execution metrics (below). |

Target options: `--scope user|project`, `--claude-dir PATH`,
`--project-dir PATH`. `install`/`uninstall` default to `--scope user`;
`status`/`doctor` inspect both scopes unless one is given.

### Task runtime

```bash
agentnexus task add "Add user model" --agent developer --files src/models --priority high --key plan:auth:1
agentnexus task add "Login endpoint" --agent developer --files src/api --depends T-0001
agentnexus task graph                     # dependency waves
agentnexus task next --parallel           # ready tasks whose file scopes do not overlap
agentnexus task start T-0001              # refuses duplicates and file conflicts
agentnexus task verify T-0001 -- pytest -q  # runs the command, records executed evidence
agentnexus task attempt T-0001 --agent debugger --note "fix null check"   # bounded
agentnexus task review T-0001 --reviewer nexus-reviewer --verdict approve
agentnexus task finding T-0001 --severity critical --summary "..."
agentnexus task resolve T-0001 F-1 --note "fixed in ..."
agentnexus task complete T-0001           # only if all quality gates pass
agentnexus task approve T-0001            # YOUR approval; interactive terminal only
agentnexus task scope T-0001 --add docs   # widen the declared file scope (conflict-checked)
agentnexus task recover [--apply]         # detect / recover interrupted tasks
```

Other subcommands: `list`, `show`, `move`, `heartbeat`, `depends`, `gates`,
`verify-approval`, `packet` (review bundle for read-only reviewers), `fail`,
`reopen`. An active task can only be changed by the session that started it. All read commands accept `--json`. Put options before `--`
in `task verify`; everything after `--` is the test command.

States: `pending`, `running`, `blocked`, `reviewing`, `testing`, `completed`,
`failed`. Exit codes: `0` ok, `1` error, `2` usage error, `3` quality
gate failed, `4` correction limit reached (task failed), `5` tests failed, `6` file-scope conflict.

**Quality gates** (all must pass for `task complete`):

Evidence is tied to the code it was produced for: each task has a **round**
that advances on every start (including after `reopen`/`recover`), correction
attempt and requested change, and each test run, review and approval stores a
**content fingerprint** of the task's declared files. Evidence from an earlier
round, or taken before those files last changed, does not count.

1. **tests** — the latest run of the current round was *executed by*
   `agentnexus task verify`, exited 0, started after the last correction, and
   the task's files are unchanged since. Required by default for
   developer/debugger/database and unassigned tasks.
2. **review** — for significant tasks (priority high/critical or
   `--significant`): an `approve` in the current round by a reviewer other than
   the implementing agent; a reviewer who requested changes must approve
   again.
3. **approval** — for critical tasks (`approval_priorities`): the latest
   final-approval verdict, after the last correction, is `approve` by either
   the orchestrator — and AgentNexus **verified from the Claude Code session
   transcript** that the approving command was issued by the orchestrator on a
   Fable or Opus model — or by you, interactively (`task approve`). The
   configured model alone never satisfies this gate; an unverified approval
   fails with an explanation.
4. **enforcement** — did AgentNexus' guard hooks actually run in the task's
   session? If not, the result says so (`[WARN]`); a critical task then
   completes only with your approval. Claude Code does not run agent hooks in
   every mode (see docs/CLAUDE-CODE.md).
5. **findings** — no open finding at a blocking severity (default: critical).

**Pin the test command** (`agentnexus config test-command -- pytest -q`, or
let `/nexus` do it after you confirm): the tests gate then accepts only that
command, `task verify ID` runs it without arguments and **refuses any other
command**. Without a pinned command the gate accepts an executed command that
exits 0 (it must be the same command as the round's last failing run) and says
that the command was not checked; `agentnexus doctor` warns about it.

**Self-healing:** each correction is recorded with `task attempt`; when the
limit is reached (default 3) and the tests still fail, the task becomes
`failed` and its dependants (transitively) `blocked`. Runs that merely
reproduce a failure do not consume the budget, but more than *limit* failing
runs since the last recorded attempt also fail the task.

**Recovery:** an active task whose heartbeat is older than 30 minutes is
reported as interrupted. A task active in *another* session
(`$AGENTNEXUS_SESSION`, else `$CLAUDE_CODE_SESSION_ID`, or `--session`) with a
fresh heartbeat is listed separately as `active_elsewhere` and is only taken
over with `--force`. `task recover --apply` returns interrupted tasks to
`pending` keeping their evidence, findings and attempt count; completed tasks
are never touched.

Settings in `.agentnexus/config.json` (all optional, validated strictly):

```json
{
  "profile": "balanced",
  "model_overrides": {},
  "quality_gates": {
    "require_tests": true,
    "review_priorities": ["high", "critical"],
    "blocking_severities": ["critical"],
    "approval_priorities": ["critical"],
    "require_verified_approval": true,
    "test_command": ["pytest", "-q"]
  },
  "self_healing": { "max_attempts": 3 },
  "recovery": { "stale_after_minutes": 30 }
}
```

### Metrics

Nothing is estimated. Each value has a named source or is reported as
unavailable:

| Metric | Source |
|---|---|
| verifications, task events | recorded by `agentnexus task` |
| task duration | state-history timestamps in `tasks.json` |
| configured model | installation manifest |
| actual runtime model, token usage | Claude Code session transcripts, via `metrics import-session` |
| reported invocation | `metrics invocation` (no model or token data) |

```bash
agentnexus metrics import-session --session-id <claude-session-id>   # nexus-* subagents only
agentnexus metrics summary [--json]
```

`import-session` reads `<claude-dir>/projects/*/<session-id>/subagents/`,
de-duplicates messages by id, stores only model names and token counts (never
message content) and does not import the same subagent twice. The transcript
format is not a documented, stable Claude Code interface; if it changes,
values come back as unavailable rather than wrong.

## Model profiles

| Role | economy | balanced (default) | maximum |
|------|---------|--------------------|---------|
| orchestrator | sonnet | **fable** | fable |
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | opus | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | haiku | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

`custom` = `balanced` plus your overrides (at least one required). If Fable is
unavailable or its usage limit is reached, see the fallback procedure in
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md#fallback-and-recovery-procedure):
`agentnexus orchestrator fallback` / `restore`. Remaining quota is **not**
exposed to AgentNexus by Claude Code and is always reported as unknown.

Values are Claude Code model aliases. Override any role with an alias
(`haiku`, `sonnet`, `opus`, `fable`, `inherit`) or a full model id:

```bash
agentnexus install --profile economy --model security=opus --model developer=claude-sonnet-5-5
```

The configured model is what AgentNexus writes into the agent file. Which
model actually runs depends on Claude Code and your plan; AgentNexus reports
the runtime model only when it can read it from a transcript.

## Safety guarantees

- Writes only `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` and
  `agentnexus/manifest.json` in the target, and `.agentnexus/` in the project.
  Never touches `settings.json`, `CLAUDE.md`, `commands/`, hooks or permissions.
- **Never overwrites** a file it did not create; user edits are preserved and
  kept on uninstall. `--dry-run` on `init`, `install` and `uninstall`.
- Refuses symlinks and paths that escape the target or project directory.
- Skills do **not** pre-approve any tool (`allowed-tools`), because
  `task verify` runs a command; every command still goes through Claude Code's
  normal permission prompt.
- Review agents cannot change anything: `nexus-reviewer`, `nexus-security` and
  `nexus-researcher` have no Bash, Write or Edit tools. Other agents carry
  guard hooks; they are defence in depth, not a sandbox — for real file-system
  isolation enable Claude Code's own sandbox (AgentNexus never changes your
  settings).
- A critical approval counts only when the approving model was verified from
  the transcript, or when you approve in your own terminal.
- `/nexus` registers skill-scoped hooks (`PostToolUse` on the `Agent` tool and
  `Stop` → `agentnexus hook post-agent`; `StopFailure` → `agentnexus hook
  stop-failure`) for the session in which it runs. It only
  reads transcripts of *finished* `nexus-*` subagents of that session, imports
  model and token counts into the current project's
  `.agentnexus/metrics.jsonl`, and always exits 0. No hook is written to any
  settings file.
- No network access, no telemetry. `task verify` runs only the command you
  pass, without a shell; it stores the exit code, duration, failing test ids
  and the last 20 output lines.

See [SECURITY.md](SECURITY.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md), [docs/PLATFORMS.md](docs/PLATFORMS.md),
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and [ROADMAP.md](ROADMAP.md).

**Platforms:** verified on macOS (Apple Silicon) only. Linux and Windows are
designed for and have CI jobs defined, but those jobs have not run yet — see
[docs/PLATFORMS.md](docs/PLATFORMS.md).

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
