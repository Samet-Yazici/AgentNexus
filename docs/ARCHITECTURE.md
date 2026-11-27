# AgentNexus Architecture (v0.2.1)

AgentNexus installs a curated, namespaced set of specialist agents and workflow
skills into an AI coding tool, and gives every project a small, plain-text,
persistent memory that those agents read and update.

v0.2.0 adds a deterministic **task runtime** on top: a persistent task graph
with enforced states, dependencies, file-conflict prevention, quality gates,
bounded self-healing and session recovery, plus local execution metrics.

On top of that sits a **Claude Code-native orchestration layer**: a Fable 5.2
`nexus-orchestrator` subagent, a universal `/nexus` entry point and an explicit
model hierarchy with a deterministic fallback procedure. Claude Code is the
primary and only provider; its verified capabilities and limits are in
[CLAUDE-CODE.md](CLAUDE-CODE.md).

## Two layers

AgentNexus never calls a model. Claude Code runs the agents; AgentNexus skills
tell it how to work and which `agentnexus` commands to call. The split is
explicit:

```
 any directory, natural-language request or /nexus
          │
          ▼
 ┌──────────────────────────┐   main session (your model)
 │ /nexus skill             │   agentnexus detect → ask → init → scan
 └────────────┬─────────────┘
              │ Agent tool
              ▼
 ┌──────────────────────────┐   subagent, model: fable (balanced)
 │ nexus-orchestrator       │   plan graph, delegate, validate, approve
 └────────────┬─────────────┘   (no Write/Edit tools)
              │ Agent tool (nested, ≤3 layers)
              ▼
 ┌──────────────────────────┐   subagents: opus / sonnet / haiku
 │ architect, security,     │   do the work; prompt-driven
 │ debugger, developer, …   │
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
├── cli_runtime.py      `detect`, `models`, `orchestrator`, `hook` commands
├── detect.py           project classification and root discovery (read-only)
├── models.py           static model validation, live `claude -p` probes, quota = unknown
├── guards.py           PreToolUse guard rules: orchestrator Bash allowlist, writer denylist, write targets
├── approvals.py        verifies which model/agent issued a review/approval record (from transcripts)
├── fingerprint.py      content digest of a task's declared files (is the evidence still about this code?)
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
| Agents | `agents/nexus-<role>.md` (orchestrator + 8 specialists) |
| Skills | `skills/nexus/SKILL.md` (entry point) and `skills/nexus-<name>/SKILL.md` (10) |
| Manifest | `agentnexus/manifest.json`              |

Everything AgentNexus writes carries the `nexus-` prefix (or is the single
`skills/nexus` entry skill) or lives under `agentnexus/`. It never touches `settings.json`, `CLAUDE.md`, `commands/`, or any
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

**Interrupted installs.** Before each file is written, the manifest is saved
with that path in a `pending` journal; after the write the path moves to
`files`. If the process dies in between, the next `install` sees a file that is
journalled as pending and byte-identical to what it would write, and adopts it
("interrupted write adopted"); a file whose hash differs from the manifest but
equals the new content is treated as already updated rather than "modified by
user". A pre-existing file that merely happens to be identical but was never
journalled is still a conflict and is never adopted — so uninstall can never
delete a file AgentNexus did not write.

### Uninstallation algorithm

For each manifest entry: remove when the on-disk hash matches the recorded hash;
`preserve` when the user modified it; `missing` when already gone. Empty
`skills/nexus-*` directories created by AgentNexus are removed. The manifest is
deleted at the end. Preserved files are reported and become ordinary user files.

### Model profiles

| Role          | economy | balanced | maximum |
|---------------|---------|----------|---------|
| orchestrator  | sonnet  | fable    | fable   |
| architect     | sonnet  | opus     | opus    |
| developer     | haiku   | sonnet   | opus    |
| debugger      | sonnet  | opus     | opus    |
| reviewer      | haiku   | sonnet   | opus    |
| security      | sonnet  | opus     | opus    |
| researcher    | haiku   | haiku    | opus    |
| database      | haiku   | sonnet   | opus    |
| documentation | haiku   | haiku    | sonnet  |

Values are Claude Code model aliases (`haiku`, `sonnet`, `opus`, `fable`,
`inherit`). `custom` is balanced plus at least one override.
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
| failed | — (`reopen` with a reason) |
| completed | — (`reopen` with a reason is the only exit) |

`completed` is reachable only through `complete`, which evaluates the gates.
A pending task whose dependency failed becomes `blocked` automatically and
returns to `pending` when the dependency is reopened; this cascades through
chains (A failed → B and C blocked). Manual blocks stay.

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
| tests | not required, **or** the run of the **current round** that *started last* has `source: executed`, `exit_code: 0`, started after the last correction attempt, used the pinned `test_command` (or, when none is pinned, the same command as the last failing run of the round), and the task's files have the same content fingerprint as when it ran |
| review | not significant, **or** no reviewer's last word (in any round) is `changes-requested`, and the current round has an `approve` by `reviewer`/`security`/`user` that is newer than the last correction, was not written by the implementing agent (per transcript, when available), and whose fingerprint still matches |
| approval | not critical (`approval_priorities`), **or** the current round's latest verdict by `orchestrator`/`user` is `approve`, newer than the last correction, fingerprint unchanged, and either (a) orchestrator: `verified_runtime_model` is set, is Fable/Opus family, and `issuer_agent_type` is `nexus-orchestrator` or `main-session`; or (b) user: recorded by `task approve` in an interactive terminal. With `require_verified_approval: false` the configured model is accepted and the result says "NOT verified". |
| findings | no open finding whose severity is in `blocking_severities` |

**Rounds (`epoch`).** Every task has a round counter. `start` (including after
`reopen` or `recover`), every `attempt` and every `changes-requested` verdict
begin a new round; each evidence entry is stamped with the round it belongs to
and the gates look only at the current one. Evidence therefore cannot be
carried across a restart, a correction or a requested change.

**Content fingerprint.** `fingerprint.scope_fingerprint` hashes the files in
the task's declared scope (ignoring caches, dependency directories,
`.agentnexus`, `.claude`, `.git`). `task verify` stores it after the run,
`task review`/`task approve` store it when the verdict is recorded, and
`task complete` recomputes it: if the files changed since, that evidence does
not count — whether or not anyone recorded an attempt. If the scope is the
whole project and exceeds 5,000 files or 200 MB, no fingerprint is taken and
only the round/time rules apply.

Tests are required for developer, debugger, database and unassigned tasks
unless `require_tests` is false or the task says otherwise. A task is
significant when its priority is in `review_priorities` (default high,
critical) unless `--significant/--not-significant` overrides it.

Only `task verify` creates executed evidence: it resolves the executable,
runs the argument list without a shell, with a timeout, outside the task lock,
and then records the result inside a transaction (re-checking the task state).

### Approval verification

`record_review` stores, for an orchestrator verdict, the task id, the configured
orchestrator model and the session id, with `verified_runtime_model: null`.
`approvals.verify_task_approvals` (run by `task complete`, `task
verify-approval`, and in memory by `task gates`) scans the session's main
transcript and `subagents/agent-*.jsonl` for the assistant message whose
Bash/PowerShell tool call contains `agentnexus task review <ID> --reviewer
orchestrator --verdict <v>`, inside this project (`cwd`), within 15 minutes
before the record. That message's `model` becomes `verified_runtime_model`;
the transcript's `agentType` becomes `issuer_agent_type`. Nothing is inferred
when no such message exists. User approvals are only created by `_approve`,
which requires a TTY, refuses when `CLAUDECODE`/`CLAUDE_CODE_SESSION_ID` is
set, and makes the user type the task id.

### Self-healing

`attempt` appends a correction record; when `len(attempts)` has reached
`max_attempts` the call fails the task (persisted even though the command
exits with an error) and blocks dependants. `record_test` fails the task when
a failing run started after the last attempt and the attempts are exhausted
(single budget: runs that only reproduce a failure cost nothing), and also when
more than `max_attempts` runs failed since the last recorded attempt, so the
loop stays bounded even if no attempt is recorded. Timestamps keep
microseconds so a run and a correction in the same second are ordered.

### Ownership and liveness

An active task belongs to the session that started it. `verify`, `attempt`,
`complete`, `heartbeat`, `scope` and `move` from a different session are
refused (`OwnershipError`); `heartbeat` never transfers ownership. A caller
with no session id (your own terminal) is not restricted. All agents inside
one Claude Code session share its id, so the CLI cannot tell them apart —
duplicate work *within* a session is prevented only by the orchestrator
calling `start` once per task.

Every CLI write on an active task refreshes its heartbeat, `task verify`
refreshes it before the (possibly long) run, and the guard hooks refresh the
heartbeat of the calling session's tasks at most every five minutes. Agents
without Bash therefore do not have to send heartbeats themselves.

### Recovery

`start` records the session id (from `--session`, `$AGENTNEXUS_SESSION` or
`$CLAUDE_CODE_SESSION_ID`) and a heartbeat. `interrupted()` lists active tasks
whose heartbeat is older than `stale_after_minutes`; `active_elsewhere()` lists
tasks of another session with a fresh heartbeat — those may still be running
and are taken over only with `recover --apply --ids … --force`. `recover`
moves tasks to `pending`, clearing the session but keeping evidence, findings,
attempts and history. `start` refuses completed tasks and tasks active in
another session, which prevents duplicate execution.

### Persistence

`TaskStore.transaction()` takes an OS-level exclusive lock on the persistent
file `.agentnexus/tasks.lock` (`fcntl.flock` on POSIX, `msvcrt.locking` on
Windows; retry up to 10 s). The OS releases it if the process dies, so there
is no stale-lock deletion and no race around it. It loads, yields the board,
and writes with `tempfile` + `os.replace` (retried briefly on Windows when a
reader holds the file). An exception discards the changes, except
`AttemptLimitError`, whose failed state is committed before re-raising.

## Orchestration layer (Claude Code)

### Entry point and project discovery

`/nexus` runs in the main session. `agentnexus detect` resolves the project
root (nearest ancestor with `.agentnexus/config.json`, never crossing into the
home directory; else the git root; else the directory itself) and classifies
it as `empty`, `new` (only README/LICENSE/… metadata), `existing` (anything
else, any language) or `initialized`. Stack marker files are reported but never
drive the classification. It refuses the home directory and the filesystem
root, and lists existing user Claude configuration (`CLAUDE.md`, agents,
skills, settings) so it is respected. The skill asks before `init`, scans an
existing project read-only before any change, then invokes `nexus-orchestrator`.

### Orchestrator and model hierarchy

`ORCHESTRATOR_MODELS` gives the orchestrator's model per profile (economy:
sonnet, balanced/maximum: fable); `custom` = balanced + overrides. The
orchestrator agent has `Agent, Read, Grep, Glob, Bash` — no Write/Edit — and
its body gets a mode banner from its configured model: *supreme* (Fable),
*fallback* (Opus), *restricted* (anything else).

### Fallback

`agentnexus orchestrator use MODEL` re-plans the installation with only the
orchestrator's model changed, so only `agents/nexus-orchestrator.md` is
rewritten — never if the user edited it. It refuses while the project has
active tasks (a safe task boundary) unless `--force`, can probe the target
model first (`--live-check`), and records an `orchestrator_switch` event. A
plain `agentnexus install` returns the orchestrator to the profile default.
Claude Code's own `--fallback-model` chain covers unavailable/overloaded
models (including in subagents) but not usage limits; remaining quota is not
exposed to AgentNexus and is reported as unknown.

### Agent permissions and guard hooks

| Agent | Tools | Guards (PreToolUse hooks in frontmatter) |
|---|---|---|
| orchestrator | Agent, Read, Grep, Glob, Bash | `guard-bash orchestrator` (allowlist) |
| architect, documentation | Read, Grep, Glob, Write, Edit | `guard-write` |
| developer, debugger, database | Read, Grep, Glob, Write, Edit, Bash | `guard-bash writer` (denylist), `guard-write` |
| reviewer, security | Read, Grep, Glob | none needed: no mutating tool exists |
| researcher | Read, Grep, Glob, WebSearch, WebFetch | none needed |

`guards.py` holds pure functions; `cli_runtime._hook_guard_*` adapt them to the
hook contract (JSON on stdin, exit 2 + stderr blocks). The orchestrator guard
fails closed on unparseable input; the writer guards fail open on internal
errors but still apply the state-file, `.claude/`, `.git/` and outside-project
rules when the task store is unreadable or the project root is unknown (those
rules are evaluated on the path alone, case- and Unicode-insensitively).

The orchestrator may call only orchestration subcommands of `agentnexus`
(`task …` except `approve`, `memory append`, `status`, `doctor`, `detect`,
`metrics summary|invocation`, `orchestrator status`, `models check` without
`--live`), only for its own project, and never with a command after `--`: it
runs tests with `agentnexus task verify <ID>` (the pinned command) or leaves
them to the implementing agent.

`guard-write` does not know which task an agent serves, but the hook input
names the session: the allowed set is the union of the write scopes of the
active tasks **of that session** (falling back to all active tasks when none
match). It therefore stops writes outside the session's running tasks, not
cross-writes between two tasks of the same session. `agentnexus agents-json` emits the
same definitions for `claude --agents`.

The table of which Claude Code mechanisms were found to enforce anything is in
[CLAUDE-CODE.md](CLAUDE-CODE.md#permission-boundaries-what-actually-enforces-what).

### Metrics hook and isolation

`/nexus` declares a skill-scoped `PostToolUse` hook on the `Agent` tool
(a skill-scoped `SubagentStop` hook registers but does not fire in Claude Code
2.1.332 — verified live). `agentnexus hook post-agent` derives the session
directory from `transcript_path`, imports only subagents whose `meta.json` says
`finished: true` (a running background agent's partial transcript would
otherwise be frozen by de-duplication), ignores non-`nexus-*` agents and
uninitialised projects, de-duplicates by agent id, and imports a transcript
only if every working directory recorded in it lies inside the project root.
Nested subagents (orchestrator → specialists) are in the same directory and
are imported too. It always exits 0.

### Project commands for agents without tools

- `agentnexus memory append progress|decisions|test-results --text …` — a
  locked, atomic append with a UTC heading. The orchestrator (no Write tool)
  uses it instead of spawning an agent to add three lines.
- `agentnexus task packet <ID>` — writes `.agentnexus/reviews/<ID>.md` with the
  changed files (`git status`), the diff against HEAD (external diff drivers,
  textconv and fsmonitor disabled), the round's test evidence, open findings
  and the scope fingerprint. Read-only reviewers read that file, so diffs do
  not have to pass through the orchestrator's context.
- `agentnexus config test-command -- <cmd>` — pins the only command
  `task verify` may run. Reserved for the user and the `/nexus` entry skill;
  the guards deny it to agents. Every change is logged as a `config_changed`
  metrics event.

## Agent team review (v0.2.1)

Reviewed against the tool lists and gates rather than the role names:

| Observation | Consequence |
|---|---|
| developer, debugger and database are identical to the CLI (same tools, same guards, same test requirement) | They differ only in prompt and model tier. `database` adds little that a scoped developer task cannot do. |
| reviewer and security are identical to the CLI (same tools, interchangeable in the review gate) | Kept separate because their prompts look for different things and the security agent runs on the stronger tier. |
| documentation doubled as "memory scribe" because the orchestrator cannot write | Replaced by `agentnexus memory append`; documentation is now only for real documentation tasks. |
| architect overlaps the orchestrator's planning step | Useful only for cross-module design; optional. |

**Test Engineer / QA agent: not justified.** Running tests is already
deterministic (`task verify`), writing them belongs to the implementer, judging
them to the reviewer. The real weakness was that the implementer chose and ran
its own test command; that is closed in code (pinned command, same-command
rule, fingerprint), not by another agent. When independent tests are wanted,
the task graph already expresses it: "T-a: write acceptance tests
(`--files tests/…`)" → "T-b: implement (`--depends T-a`, `--files src/…`)";
the write guard keeps the implementer out of the tests.

**Recommendation — smallest effective team:** orchestrator, developer,
reviewer, researcher (4), plus debugger as the fifth for its stronger model and
the attempt loop; architect and security optional; fold `database` into
developer. v0.2.1 keeps all nine agents installed to avoid changing behaviour
in a stabilisation release. Whether to consolidate is decided by measurement,
not by this recommendation: see `docs/plans/V0.3.0_ARCHITECTURE.md` §14.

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

- Only Claude Code is implemented (by design until it is stable).
- Orchestration quality depends on the models following the prompts; the CLI
  can only enforce rules on what is recorded through it.
- Guard hooks depend on Claude Code running them: not in `claude -p` with
  project-level agent files; user-level agent files not yet verified.
- The writer Bash guard is a denylist and `guard-write` covers only the
  Write/Edit tools: a writing agent's Bash is not confined to its task's files.
- Review and finding records are *reported* by whoever calls the CLI; the
  transcript check only rejects a review written by the implementing agent, and
  only when the transcript is available.
- The interactive user approval can be forged by a process that detaches
  itself from the Claude Code process tree and drives a pseudo-terminal; the
  guards deny the obvious routes but this is not a cryptographic boundary.
- Agents inside one Claude Code session share a session id; the CLI cannot
  prevent two of them from working on the same task if both are told to.
- Approval verification relies on transcript files that a local process could
  forge; it is not cryptographic.
- Fable's usage limit cannot be detected in advance or switched automatically;
  the fallback is a manual (but safe and deterministic) command.
- Natural-language activation of `/nexus` is Claude's choice, not guaranteed.
- Platform support beyond macOS arm64 is designed and has CI jobs defined, but
  has not executed (see PLATFORMS.md).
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
