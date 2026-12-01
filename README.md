<p align="center"><img src="docs/assets/agentnexus-banner.svg" alt="AgentNexus" width="960"></p>

<p align="center"><img alt="Version" src="https://img.shields.io/badge/version-0.4.0--rc.2-6366f1"> <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB"> <img alt="License" src="https://img.shields.io/badge/license-MIT-green"> <img alt="Agents" src="https://img.shields.io/badge/agents-9-4338ca"> <img alt="Tests" src="https://img.shields.io/badge/validated%20tests-1070-green"></p>

# AgentNexus

[Türkçe](README.tr.md)

AgentNexus is an open-source orchestration layer for [Claude Code](https://docs.claude.com/en/docs/claude-code).
It installs a team of **specialist agents**, a set of **workflow skills**, a
**per-project memory**, and a **deterministic task runtime** that turns a
request into planned, isolated, tested and integrated work.

> **Status: v0.4.0-rc.2 — pre-release.** Claude Code is the only provider.
> Download the wheel or Windows pilot ZIP from the
> [GitHub release](https://github.com/Samet-Yazici/AgentNexus/releases/tag/v0.4.0-rc.2),
> or install from its checkout. Not on PyPI. Historical Claude Code reference:
> 2.1.332; this release has no new live-model verification. See
> [docs/PLATFORMS.md](docs/PLATFORMS.md) for executed platform checks.

**New in rc.2:** custom memory/checkpoint skills have separate
main-session handling. `agentnexus extensions list --query design --limit 5 --json`
discovers configured Claude Code skills and enabled plugins as small metadata.
Writing specialists can invoke suitable inline skills under a task/identity
guard; Fable and reviewers keep their existing tool restrictions. MCP entries
show configuration, not verified connectivity. See [extension compatibility](docs/EXTENSIONS.md).

Privacy and evidence fixes reject oversized learning text, redact
failing test IDs and block missing or stale content evidence. See the
[changelog](CHANGELOG.md) for scope and compatibility details.

Scope/state fixes prevent Unicode aliases from running as parallel
writers and preserve learning history through state backups and location moves.

Review/isolation fixes require the named read-only reviewer's
transcript decision bound to the packet's project, round and fingerprint.
Nested independent projects are excluded from agent commands and transcript imports.
Existing unverified reviews need a fresh packet/response or your terminal approval.

Output/learning fixes bound test-output memory and stop verification
above 128 MiB of combined output. Learning-note quotas are checked under the
write lock; rule approval refuses context that changed during your confirmation.

Installation/storage fixes serialize installers and retain replaced
files for recovery. Learning uses incremental records and archived checkpoints
instead of loading every historical copy. Format 2 stores require the updated
runtime; see [learning storage](docs/LEARNING.md) for compatibility and retention.

**Install once, use everywhere:**

```bash
uv tool install .         # or: pipx install .   (from a checkout)
agentnexus install        # once, into ~/.claude
cd any/project && claude  # then: /nexus add OAuth login with tests
```

`/nexus` detects the kind of directory, asks before creating project memory,
scans existing code before changing it, and hands the request to a **Fable
orchestrator** that plans a task graph and delegates to Opus/Sonnet/Haiku
specialists. Each task then goes through the same deterministic path:

```
plan ──► begin ──► specialist works ──► finish
          │         in its own           │
          │         git worktree         ├─ commit the task's work
          ├─ task branch + worktree      ├─ run the pinned tests
          ├─ baseline test run (fixes)   ├─ quality gates on the real diff
          └─ task packet for the agent   ├─ integrate + re-test if needed
                                         └─ complete; fast-forward your branch
                                            (never over uncommitted changes)
```

## AgentNexus at a glance

![Balanced agent architecture](docs/assets/agentnexus-architecture.svg)

### Development workflow

```mermaid
flowchart TD
 A[Request / nexus] --> B[Plan and task graph]
 B --> C[Specialists and task workspaces]
 C --> D[Tests and quality gates]
 D -->|Fail| E[Bounded correction]
 E --> D
 D -->|Pass| F[Integration]
 F --> G[Project memory and report]
```

### Measured performance

![Benchmark comparison](docs/assets/agentnexus-benchmarks.svg)

Eight scenarios, one run each; some measurements predate the final fixes. API-equivalent cost: USD 5.42 → 2.88; duration: 878 → 429 seconds. Historical v0.3.0 baseline: 674 automated tests and 23/23 CI jobs (7d32c00). The current release passed 1070 deterministic tests locally on macOS; current CI results are recorded in the platform document. The historical 25 live tests passed across different code revisions.

| Platform | Historical v0.3.0 CI | Historical live Claude Code |
|---|---|---|
| macOS Apple Silicon | Passed | Verified |
| macOS Intel | Passed | Not verified |
| Windows / Linux | Passed | Not verified |
| macOS Desktop | — | Partial; fixes not retested in Desktop |

[Platform details](docs/PLATFORMS.md) · [Security limitations](SECURITY.md)

## What is enforced and what is prompted

AgentNexus is a CLI; it does not call models. Claude Code runs the agents,
guided by AgentNexus prompts. The prompts call `agentnexus` commands, and those
commands enforce rules in code:

| Enforced deterministically by `agentnexus` | Guided by prompts |
|---|---|
| Task states, dependencies, cycle rejection, auto-blocking | Understanding the request |
| One git worktree and branch per task; no two running tasks with overlapping declared files | Choosing which agents to use |
| One writing agent per task and round (agent identity from Claude Code's hook input) | Splitting work and declaring files |
| Evidence bound to the task's commit; stale evidence does not count | Judging whether a result is good |
| Scope check on the **actual diff** (also sees changes made with shell commands) | Analysing test failures |
| Tests: executed by AgentNexus with the pinned command; re-run on the integrated result when it differs | Reviewing code |
| Bug fixes: a failing run must precede the passing one | |
| A task that changes existing test files needs an independent review | |
| Bounded self-healing (default 3 attempts), interruption detection, recovery | |
| Your branch moves only by fast-forward; uncommitted changes are never overwritten | |

If a model skips the CLI, the rules cannot apply. Guard hooks and quality gates
make that visible; they do not make it impossible (see [SECURITY.md](SECURITY.md)).

## What you get

**1 orchestrator + 8 specialists** (models of the default `balanced` profile):

| Agent | Model | Purpose | Tools |
|-------|-------|---------|-------|
| `nexus-orchestrator` | Fable | objectives, strategy, delegation, conflict resolution, final approval — never codes | Agent, Bash (allowlisted by a guard hook) |
| `nexus-architect` | Opus | technical lead: design, trade-offs, task breakdown | Read, Grep, Glob, Write, Edit |
| `nexus-security` | Opus | security review — read-only **by tool restriction** | Read, Grep, Glob |
| `nexus-debugger` | Opus | reproduce → root cause → minimal fix | + Write, Edit, Bash |
| `nexus-developer` | Sonnet | implement planned tasks with tests | + Write, Edit, Bash |
| `nexus-reviewer` | Sonnet | correctness and quality review — read-only **by tool restriction** | Read, Grep, Glob |
| `nexus-database` | Sonnet | schemas, migrations, queries | + Write, Edit, Bash |
| `nexus-researcher` | Haiku | locating code, routine research | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-documentation` | Haiku | docs, project memory notes | Read, Grep, Glob, Write, Edit |

The orchestrator is built to be cheap: it has only the two tools it needs, a
pinned reasoning effort, batched commands (one call starts a batch of tasks,
one call finishes them) and one-line delegation prompts — every task gets a
*packet file* with everything its agent needs.

**11 skills:** `nexus` (universal entry point), `nexus-brain`, `nexus-init`,
`nexus-scan`, `nexus-plan`, `nexus-dev`, `nexus-fix`, `nexus-test`,
`nexus-audit`, `nexus-continue`, `nexus-status`.

**Where things live**

| Location | Content |
|---|---|
| `<project>/.agentnexus/config.json` | profile, model overrides, gate / workspace / integration settings |
| `<project>/.agentnexus/memory/*.md` | `architecture` (with a block generated from the real project layout and completed tasks), `decisions`, `progress` and `test-results` (both written by the CLI at every completion / test run), generated `task-board` |
| `<project>/.agentnexus/packets/`, `reviews/` | task packets and review packets (generated) |
| `<project>/.agentnexus/worktrees/<task>/` | task workspaces (git worktrees; self-ignoring directory) |
| `~/.agentnexus/projects/<id>/` | **task state**: snapshot `tasks.json`, append-only `journal.jsonl`, metrics, guard trace, backups |

Task state is kept outside the project on purpose: task worktrees are copies of
the project tree, and state inside the tree would exist once per copy. Use
`agentnexus state show` to see the location, `state export` for a copy, and
`state location project` (your own terminal) to keep it in `.agentnexus/`
instead — for example when a sandbox forbids writing to your home directory.

## Requirements

- Python 3.10+, no runtime dependencies.
- `git` for task workspaces (optional: without a git repository tasks work
  directly in the project directory and this is reported).
- Claude Code to *use* the agents. The `agentnexus` command must be on `PATH`
  inside Claude Code.

## Install

```bash
uv tool install .          # isolated, puts `agentnexus` on PATH
# or: pipx install .   /   python -m pip install .
agentnexus install         # agents + skills into ~/.claude (namespaced nexus-*)
agentnexus doctor          # environment, installation, state, workspace checks
```

`agentnexus install --scope project` installs into `<project>/.claude`
instead. Guard hooks of project-scope agents do **not** run in `claude -p`;
prefer the user scope.

## Quick start

Inside Claude Code, in any directory:

```
/nexus build a small CLI to-do app with tests
/nexus the test suite fails — find out why and fix it
/nexus-continue
```

In an empty directory `/nexus` asks whether it may create project memory and a
git repository. In an existing repository verified work first lands on the
branch `agentnexus/integration`; `/nexus` then asks whether to apply it to your
branch (`agentnexus integrate --apply`, fast-forward only). To apply
automatically: `agentnexus config set integration.apply auto`.

## Commands

| Command | Description |
|---------|-------------|
| `init [--git] [--profile P]` | Create `.agentnexus/` (never overwrites). `--git`: also create a repository if there is none. In a temporary scratch workspace of the Claude desktop app it refuses unless `--allow-temporary` is given. |
| `install` / `uninstall` | Install or remove the namespaced agents and skills. `--dry-run` shows the plan. |
| `status`, `doctor` | Installations, project memory, task state, workspace mode, integrity checks. |
| `brief` | One compact snapshot: pinned tests, workspace mode, interrupted / active / ready tasks. |
| `task …` | Task graph and lifecycle (below). |
| `integrate [--apply]` | Integrated work waiting for your branch; `--apply` fast-forwards. |
| `workspace list\|prune` | Task workspaces; `prune` removes clean ones of completed tasks. |
| `state show\|check\|repair\|backup\|export\|migrate\|location` | Where task state lives; verify, repair, back up, export, migrate from v0.2.x, relocate. |
| `config show\|test-command\|set` | Settings; pin the only command the tests gate accepts; change `integration.apply`, `workspace.mode`, `workspace.cleanup`. |
| `memory append NOTE --text …` | Locked, atomic dated append to `progress`, `decisions` or `test-results`. |
| `orchestrator status\|fallback\|restore\|use` | Orchestrator model; step Fable → Opus → Sonnet and back at a safe task boundary. |
| `models check [--live]` | Validate configured models; `--live` probes the account. |
| `metrics summary\|import-session` | Model calls, input / output / cache-read / cache-write tokens and agent time per agent, read from Claude Code session data; nothing is estimated, cost and quota are reported as unknown. |
| `approval …`, `task approve` | Your own approval, in your own terminal. |
| `learn status\|list\|show\|inspect\|approve\|reject\|disable\|rollback\|add\|export\|doctor` | What the project learned from its own tasks and your corrections, and your decisions about it — see [docs/LEARNING.md](docs/LEARNING.md). |
| `sandbox-settings` | Print (never write) a Claude Code sandbox profile that works with AgentNexus. |
| `detect`, `agents-json`, `hook …` | Directory classification; agent definitions for `claude --agents`; hook handlers. |

### Task lifecycle

```bash
agentnexus task add "Add user model" --agent developer --files src/models --files tests/test_models.py --key plan:auth:1
agentnexus task add "Fix token expiry" --agent debugger --kind fix --files src/auth --files tests/test_auth.py
agentnexus task add "Handle empty input" --agent developer --files src/cli.py --fixes T-0001:F-2   # closes that finding when it completes
agentnexus task begin                 # start the conflict-free ready batch: workspaces, baseline, packets
agentnexus task finish T-0001 T-0002  # commit, test, gates, integrate, complete
agentnexus integrate --apply          # fast-forward your branch (unless integration.apply=auto)
```

Exit codes of `task`: `0` ok · `1` error · `2` usage · `3` quality gate failed ·
`4` correction limit reached (task failed) · `5` tests failed · `6` file
conflict with a running task · `7` merge conflict with work integrated meanwhile.

Other subcommands: `list`, `show`, `next`, `graph`, `start`, `verify`,
`complete`, `attempt`, `review`, `finding`, `resolve`, `scope`, `sync`,
`waive`, `packet`, `gates`, `move`, `heartbeat`, `depends`, `fail`, `reopen`,
`recover`, `approve`, `verify-approval`.

**Quality gates** — all must pass before a task completes:

| Gate | Rule |
|---|---|
| scope | every path changed on the task branch lies inside the declared files (task workspaces only) |
| tests | the latest run was executed by AgentNexus with the pinned command, passed, and the content is unchanged since |
| reproduction | bug fixes (`--kind fix`): a failing run of the same command is recorded before the passing one; a non-critical task may record why that is impossible (`task waive`) |
| review | priority high/critical, `--significant`, **or any change to an existing test file**: an independent reviewer approved this round |
| approval | critical tasks: the orchestrator's approval, with the approving model verified from the session transcript (Fable/Opus), or yours in your own terminal |
| enforcement | were AgentNexus' guard hooks observed in the task's session? If not it says so; critical tasks then need your approval |
| findings | no open finding at a blocking severity |

Evidence is bound to content: in a task workspace to the git tree of the task
commit, otherwise to a hash of the declared files. A run made on other content
does not count, and an unchanged passing run is not repeated.

**Pin the test command** (`agentnexus config test-command -- pytest -q`, or let
`/nexus` do it after you confirm). Agents cannot pin or change it.

Settings in `.agentnexus/config.json` (all optional, validated strictly):

```json
{
  "profile": "balanced",
  "quality_gates": {
    "test_command": ["pytest", "-q"],
    "require_reproduction_for_fixes": true,
    "review_when_tests_change": true
  },
  "self_healing": { "max_attempts": 3 },
  "workspace": { "mode": "auto", "link": ["node_modules"], "cleanup": "on-complete" },
  "integration": { "apply": "manual" },
  "state": { "location": "user" }
}
```

`workspace.link` lists untracked paths (dependency directories) to link into
every task workspace.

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

`custom` = `balanced` plus your overrides: `agentnexus install --model
security=opus`. If Fable is unavailable or its usage limit is reached:
`agentnexus orchestrator fallback` / `restore`
([procedure](docs/CLAUDE-CODE.md#fallback-and-recovery-procedure)). Remaining
quota is not exposed to AgentNexus and is always reported as unknown; the
runtime model is reported only when it was read from Claude Code's output.

## Safety — what is and is not promised

- Installs only `agents/nexus-*.md`, `skills/nexus*/SKILL.md` and
  `agentnexus/manifest.json` in the Claude Code directory. Never touches
  `settings.json`, `CLAUDE.md`, permissions or your own agents and skills, and
  never overwrites a file it did not create.
- **Your uncommitted work is never overwritten or discarded.** Task workspaces
  are created from commits; a task whose files have uncommitted changes works
  in the project directory instead and says so; your branch is updated only by
  `git merge --ff-only`.
- AgentNexus commits on `agentnexus/*` branches with its own identity
  (`AgentNexus <agentnexus@users.noreply.invalid>`), without your git hooks and
  without signing.
- Review agents have no Bash, Write or Edit tools. Writing agents carry guard
  hooks (declared files, state files, destructive commands, their own
  workspace).
- **Sandbox or workspaces, not both:** Claude Code's sandbox forbids writing
  `.git/worktrees/`, so in a sandboxed session tasks work in the project
  directory (as in v0.2.x) and the report says so.
- **Not promised:** task workspaces and guard hooks are *coordination*, not a
  security sandbox. An agent's shell can write outside its workspace and can
  modify AgentNexus state. For file-system confinement use Claude Code's own
  sandbox (unavailable on native Windows); `agentnexus sandbox-settings`
  prints a profile. AgentNexus never changes your settings. Details and the
  full list of known limits: [SECURITY.md](SECURITY.md).
- No network access, no telemetry.

More: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
[docs/CLAUDE-CODE.md](docs/CLAUDE-CODE.md) ·
[docs/PLATFORMS.md](docs/PLATFORMS.md) ·
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) · [ROADMAP.md](ROADMAP.md) ·
[CHANGELOG.md](CHANGELOG.md)

## Upgrading from v0.2.x

Run `agentnexus install` (updates the agents and skills; your edits are kept).
Task state in `.agentnexus/tasks.json` is migrated by the first task command,
or explicitly with `agentnexus state migrate`: it is validated, backed up, and
the old files are moved to `.agentnexus/legacy/` — nothing is deleted.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                      # deterministic suite; live Claude Code tests are opt-in
python benchmarks/bench_cli.py "$(command -v agentnexus)"
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
