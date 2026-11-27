# AgentNexus

[Türkçe](README.tr.md)

AgentNexus is an open-source, cross-platform orchestration layer for AI coding
tools. It installs a team of **specialist agents**, a set of **workflow skills**
and a **per-project memory** — and, since v0.2.0, a **deterministic task
runtime** that enforces dependencies, file-conflict prevention, quality gates,
bounded self-healing and session recovery.

> **Status: v0.2.0 (alpha).** The only implemented provider is **Claude Code**.
> Codex and Gemini CLI are planned; selecting them today returns a clear
> "not implemented" error instead of doing nothing silently.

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

| Agent | Purpose | Tools |
|-------|---------|-------|
| `nexus-architect` | design, trade-offs, task breakdown | Read, Grep, Glob, Write, Edit |
| `nexus-developer` | implement planned tasks with tests | + Bash |
| `nexus-debugger` | reproduce → root cause → minimal fix | + Bash |
| `nexus-reviewer` | correctness and quality review (read-only) | Read, Grep, Glob, Bash |
| `nexus-security` | security audit (read-only) | Read, Grep, Glob, Bash |
| `nexus-researcher` | evidence-based technical research | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-database` | schemas, migrations, queries | + Bash |
| `nexus-documentation` | docs that match the code | Read, Grep, Glob, Write, Edit |

**10 skills:** `nexus-brain` (central orchestrator), `nexus-init`,
`nexus-scan`, `nexus-plan`, `nexus-dev`, `nexus-fix`, `nexus-test`,
`nexus-audit`, `nexus-continue`, `nexus-status`.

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

Then, inside Claude Code: `/nexus-brain add OAuth login with tests`, or the
individual skills `/nexus-scan`, `/nexus-plan`, `/nexus-dev`, `/nexus-test`,
`/nexus-continue`.

## Commands

| Command | Description |
|---------|-------------|
| `init [--profile P] [--dry-run]` | Create `.agentnexus/config.json` and memory files. Existing files are kept. |
| `install [--profile P] [--model ROLE=MODEL]... [--dry-run]` | Install agents and skills. Exit 2 if any file was skipped due to a conflict. |
| `uninstall [--dry-run]` | Remove unmodified files listed in the manifest. |
| `status [--json]` | User **and** project installations (agents, skills, missing/modified files), effective scope, memory health. |
| `doctor [--no-detect] [--json]` | Python, Claude Code, both installation scopes, manifest integrity, config, task store, interrupted tasks. Exit 1 on failure. |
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
agentnexus task recover [--apply]         # detect / recover interrupted tasks
```

Other subcommands: `list`, `show`, `move`, `heartbeat`, `depends`, `gates`,
`fail`, `reopen`. All read commands accept `--json`. Put options before `--`
in `task verify`; everything after `--` is the test command.

States: `pending`, `running`, `blocked`, `reviewing`, `testing`, `completed`,
`failed`. Exit codes: `0` ok, `1` error, `2` usage error, `3` quality
gate failed, `4` correction limit reached (task failed), `5` tests failed, `6` file-scope conflict.

**Quality gates** (all must pass for `task complete`):

1. **tests** — the latest test evidence was *executed by* `agentnexus task
   verify`, exited 0, and is newer than the last correction attempt. Required
   by default for developer/debugger/database and unassigned tasks.
2. **review** — for significant tasks (priority high/critical or
   `--significant`): the latest review is `approve` by someone other than the
   implementing agent.
3. **findings** — no open finding at a blocking severity (default: critical).

**Self-healing:** each correction is recorded with `task attempt`; when the
limit is reached (default 3) the task becomes `failed` and its dependants
`blocked`. Independently, more than *limit* consecutive failing `verify` runs
also fail the task.

**Recovery:** an active task whose session differs from the current one
(`$AGENTNEXUS_SESSION`, else `$CLAUDE_CODE_SESSION_ID`, or `--session`) or whose
heartbeat is older than 30 minutes is reported as interrupted. `task recover
--apply` returns it to `pending` keeping its evidence, findings and attempt
count; completed tasks are never touched.

Settings in `.agentnexus/config.json` (all optional, validated strictly):

```json
{
  "profile": "balanced",
  "model_overrides": {},
  "quality_gates": {
    "require_tests": true,
    "review_priorities": ["high", "critical"],
    "blocking_severities": ["critical"]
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
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | sonnet | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | sonnet | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

Values are Claude Code model aliases. Override any role with an alias
(`haiku`, `sonnet`, `opus`, `inherit`) or a full model id:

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
- No network access, no telemetry. `task verify` runs only the command you
  pass, without a shell; it stores the exit code, duration, failing test ids
  and the last 20 output lines.

See [SECURITY.md](SECURITY.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
and [ROADMAP.md](ROADMAP.md).

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
