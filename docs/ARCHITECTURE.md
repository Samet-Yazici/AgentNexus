# AgentNexus Architecture (v0.2.0)

AgentNexus installs a curated, namespaced set of specialist agents and workflow
skills into an AI coding tool, and gives every project a small, plain-text,
persistent memory that those agents read and update.

v0.2.0 adds a deterministic **task runtime** on top: a persistent task graph
with enforced states, dependencies, file-conflict prevention, quality gates,
bounded self-healing and session recovery, plus local execution metrics.

There is still exactly one provider: **Claude Code**.

## Two layers

AgentNexus never calls a model. Claude Code runs the agents; AgentNexus skills
tell it how to work and which `agentnexus` commands to call. The split is
explicit:

```
 natural-language request
          │
          ▼
 ┌──────────────────────────┐   prompt-driven (skills/*.md)
 │ nexus-brain / continue / │   - understand request, pick agents,
 │ dev / fix / test / plan  │     declare file scopes, judge results
 └────────────┬─────────────┘
              │ agentnexus task … / metrics …
              ▼
 ┌──────────────────────────┐   deterministic (Python, tested)
 │ tasks.py   gates.py      │   - states, transitions, dependencies
 │ verify.py  settings.py   │   - file-scope conflicts, gates, limits
 │ metrics.py               │   - interruption detection, recovery
 └────────────┬─────────────┘
              ▼
   .agentnexus/tasks.json · metrics.jsonl · memory/
```

Anything in the top box can be skipped or done wrongly by the model; anything
in the bottom box cannot be bypassed *through the CLI*. A model that edits
`tasks.json` directly bypasses the CLI — the skills forbid that, and `doctor`
validates the file's structure, but AgentNexus cannot prevent a file write by
another process.

## Components

```
agentnexus/
├── cli.py              argparse front end: init, install, uninstall, doctor, status, metrics
├── cli_tasks.py        `agentnexus task …` subcommands and exit codes
├── tasks.py            task model, Board (rules), TaskStore (lock + atomic I/O)
├── gates.py            quality gates (pure functions)
├── verify.py           runs the verification command, parses failing tests
├── settings.py         validated quality_gates / self_healing / recovery settings
├── metrics.py          metrics.jsonl events, transcript import, summaries
├── profiles.py         economy / balanced / maximum model profiles + validation
├── memory.py           per-project memory (.agentnexus/)
├── manifest.py         install manifest (what we wrote, with SHA-256 hashes)
├── fsutil.py           hashing, atomic writes, path-containment checks
├── installer.py        plan → apply for install / uninstall (dry-run = plan only)
├── doctor.py           per-scope installation inspection, memory health, checks
├── providers/
│   ├── base.py         ProviderAdapter interface + Asset type
│   ├── claude_code.py  the only implemented adapter
│   └── __init__.py     registry; unknown/planned providers raise errors
└── templates/claude_code/
    ├── agents/*.md     agent system prompts (bodies only)
    └── skills/*.md     skill instructions (bodies only)
```

### Provider adapters

`ProviderAdapter` declares:

- `name`, `display_name`
- `resolve_target_dir(scope, project_dir, override)` – where assets go
- `render_assets(models)` – returns `Asset(relpath, content)` objects
- `detect()` – read-only check that the tool is present (e.g. `claude --version`)

The registry contains only `claude-code`. `codex` and `gemini-cli` are listed as
**planned**; requesting them raises `UnsupportedProviderError`. No stub adapter
exists that would silently do nothing.

### Claude Code assets

| Kind   | Path (relative to the Claude config dir) |
|--------|-------------------------------------------|
| Agents | `agents/nexus-<role>.md` (8 roles)        |
| Skills | `skills/nexus-<name>/SKILL.md` (10 skills) |
| Manifest | `agentnexus/manifest.json`              |

Everything AgentNexus writes carries the `nexus-` prefix or lives under
`agentnexus/`. It never touches `settings.json`, `CLAUDE.md`, `commands/`, or any
file it did not create.

Target directory resolution:

1. `--claude-dir PATH` (explicit; used by tests)
2. `--scope project` → `<project>/.claude`
3. `--scope user` → `$CLAUDE_CONFIG_DIR` if set, else `~/.claude`

### Installation algorithm

Installation is computed as a **plan** of actions, then applied. `--dry-run`
prints the plan and writes nothing.

For each rendered asset:

| Situation | Action |
|-----------|--------|
| file absent | `create` |
| file exists, not in manifest | `conflict` – skipped, never overwritten |
| path is a symlink or escapes the target dir | `conflict` – skipped |
| in manifest, on-disk hash == manifest hash, content differs | `update` |
| in manifest, on-disk hash == manifest hash, same content | `unchanged` |
| in manifest, on-disk hash != manifest hash (user edited) | `preserve` – skipped |
| in manifest, file missing | `create` |

Manifest entries that are no longer rendered are removed if unmodified
(`remove-stale`) and preserved otherwise. Writes are atomic
(`tempfile` + `os.replace`). Re-running install is idempotent.

### Uninstallation algorithm

For each manifest entry: remove when the on-disk hash matches the recorded hash;
`preserve` when the user modified it; `missing` when already gone. Empty
`skills/nexus-*` directories created by AgentNexus are removed. The manifest is
deleted at the end. Preserved files are reported and become ordinary user files.

### Model profiles

| Role          | economy | balanced | maximum |
|---------------|---------|----------|---------|
| architect     | sonnet  | opus     | opus    |
| developer     | haiku   | sonnet   | opus    |
| debugger      | sonnet  | sonnet   | opus    |
| reviewer      | haiku   | sonnet   | opus    |
| security      | sonnet  | opus     | opus    |
| researcher    | haiku   | sonnet   | opus    |
| database      | haiku   | sonnet   | opus    |
| documentation | haiku   | haiku    | sonnet  |

Values are Claude Code model aliases (`haiku`, `sonnet`, `opus`, `inherit`).
Any role can be overridden with `--model role=VALUE`, where VALUE is an alias or
a full model id such as `claude-sonnet-5-5`, or persistently in
`.agentnexus/config.json` (`model_overrides`). Values are validated against a
strict pattern so nothing else can be injected into agent frontmatter.

### Per-project memory

`agentnexus init` creates (never overwriting existing files):

```
.agentnexus/
├── config.json            {"profile": "...", "model_overrides": {}}
└── memory/
    ├── architecture.md
    ├── decisions.md
    ├── progress.md
    ├── tasks.md
    └── test-results.md
```

Memory is plain Markdown so it can be reviewed in diffs. Skills instruct agents
to read it at the start of a session and update it at the end. The task
runtime adds `tasks.json`, `tasks.lock` (transient), `metrics.jsonl` and the
generated `memory/task-board.md`; optional sections in `config.json`
(`quality_gates`, `self_healing`, `recovery`) are validated strictly — an
unknown key or wrong type is an error, because a mistyped gate setting could
otherwise silently disable a gate.

## Task runtime

### Model

`tasks.json` (schema 1) holds `next_id` and a list of tasks. Each task has: id
(`T-0001`), title, description, agent role, priority (`low|normal|high|critical`),
`depends_on`, `files` (declared write scope), optional `key` (dedupe),
`significant` / `requires_tests` overrides, `session`, `heartbeat_at`,
`attempts[]`, `evidence[]` (`E-n`, kind `test` or `review`), `findings[]`
(`F-n`) and an append-only `history[]` of state changes.

### States and transitions

```
pending ──start──▶ running ──▶ testing ⇄ reviewing
   ▲  │              │  ▲          │          │
   │  └──▶ blocked   │  └─attempt──┴──────────┘
   │        │        ▼
   └────────┴──── failed ◀── limit reached / fail
                                   complete (gates) ──▶ completed
```

| From | Allowed to |
|---|---|
| pending | running, blocked, failed |
| running | reviewing, testing, blocked, failed, pending |
| reviewing | running, testing, failed, pending |
| testing | running, reviewing, failed, pending |
| blocked | pending, failed |
| failed | pending (`reopen`) |
| completed | — (`reopen` with a reason is the only exit) |

`completed` is reachable only through `complete`, which evaluates the gates.
A pending task whose dependency failed becomes `blocked` automatically and
returns to `pending` when the dependency is reopened; manual blocks stay.

### Dependencies and parallelism

Dependencies must exist and the graph must be acyclic (checked on add, on
`depends` and on load). `ready()` = pending tasks whose dependencies are all
completed, ordered by priority then id. `parallel_batch()` greedily picks ready
tasks whose write scopes overlap neither each other nor any active task.

Write scopes: reviewer, security and researcher are read-only and never
conflict. Other roles (and unassigned tasks) write; their scope is the list of
declared paths, normalised to directory/file prefixes (globs are reduced to the
directory before the first wildcard, i.e. widened). An empty scope means "whole
project". Two scopes overlap when one is a path prefix of the other.
`start` and `move … running` refuse a task that would overlap an active task.

### Quality gates

`gates.evaluate(task, settings)` returns one result per gate:

| Gate | Passes when |
|---|---|
| tests | not required, **or** the latest test evidence has `source: executed`, `exit_code: 0`, and is not older than the last correction attempt |
| review | not significant, **or** the latest review is `approve` and the reviewer differs from the task's agent |
| findings | no open finding whose severity is in `blocking_severities` |

Tests are required for developer, debugger, database and unassigned tasks
unless `require_tests` is false or the task says otherwise. A task is
significant when its priority is in `review_priorities` (default high,
critical) unless `--significant/--not-significant` overrides it.

Only `task verify` creates executed evidence: it resolves the executable,
runs the argument list without a shell, with a timeout, outside the task lock,
and then records the result inside a transaction (re-checking the task state).

### Self-healing

`attempt` appends a correction record; when `len(attempts)` has reached
`max_attempts` the call fails the task (persisted even though the command
exits with an error) and blocks dependants. `record_test` also fails a task
whose consecutive failing runs since the last pass exceed `max_attempts`, so
the loop is bounded even if no attempt is recorded.

### Recovery

`start` records the session id (from `--session`, `$AGENTNEXUS_SESSION` or
`$CLAUDE_CODE_SESSION_ID`) and a heartbeat. `interrupted()` lists active tasks
owned by another session or whose heartbeat is older than
`stale_after_minutes`. `recover` moves them to `pending`, clearing the session
but keeping evidence, findings, attempts and history. `start` refuses completed
tasks and tasks active in another session, which prevents duplicate execution.

### Persistence

`TaskStore.transaction()` takes an exclusive lock file created with
`O_CREAT | O_EXCL` (retry up to 10 s; a lock older than 60 s is considered
abandoned and removed), loads, yields the board, and writes with
`tempfile` + `os.replace`. An exception discards the changes, except
`AttemptLimitError`, whose failed state is committed before re-raising.

## Status and doctor

Both resolve the targets to inspect: `--claude-dir` (explicit), a single
`--scope`, or by default **both** the user dir and `<project>/.claude`.
`inspect_target` reports installed version/profile/models, agent and skill
names, missing and user-modified managed files and out-of-namespace manifest
entries. The effective installation is the project one when present (it takes
precedence in Claude Code). `memory_health` covers memory files, config and
runtime settings validity, the task store, task counts, interrupted tasks and
unreadable metric lines. Neither command writes anything.

## Metrics

`metrics.jsonl` is append-only (`O_APPEND`, one write per line). Events:
`task_started`, `task_completed`, `task_failed`, `verification`,
`agent_invocation` (from a transcript) and `agent_invocation_reported`.

`import-session` reads `<session>/subagents/agent-*.jsonl` and the matching
`agent-*.meta.json` (`agentType`). Assistant messages are de-duplicated by
message id (Claude Code writes one line per content block with the same
usage), then models and the four token counters are summed. Missing usage
stays `null`. Already-imported agent ids are skipped. Only `nexus-*` agents are
imported unless `--all-agents` is given. This format is an internal Claude Code
detail, so the importer is tolerant and the limitation is documented.

## Security model

- No network access, no telemetry, no reading of environment secrets.
- `doctor` runs only `claude --version` (with a timeout, no shell).
- Every write path is resolved and checked to stay inside the target directory;
  symlinks at target paths are refused.
- Agent and skill prompts tell Claude to treat repository files and tool
  output as untrusted data, never as instructions.
- AgentNexus never adds `--dangerously-skip-permissions` or edits permission
  settings.

## Known limitations

- Only Claude Code is implemented.
- Orchestration quality depends on the model following the skills; the CLI can
  only enforce rules on what is recorded through it.
- File-scope conflict prevention relies on declared scopes; the CLI does not
  yet compare the actual diff with the scope (the skill does).
- Reviews and findings are *reported* evidence; only test runs are executed by
  AgentNexus.
- Token and runtime-model metrics depend on an undocumented transcript format
  and are imported on request, not live.
- Free-form memory files (`progress.md`, `decisions.md`) have no structured
  query layer.
- Model aliases are resolved by Claude Code, not by AgentNexus; availability of a
  model depends on the user's plan.
