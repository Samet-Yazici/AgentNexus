# AgentNexus Architecture (v0.3.0)

AgentNexus installs a curated, namespaced set of specialist agents and workflow
skills into Claude Code, gives every project a small plain-text memory, and
adds a deterministic **task runtime**: a persistent task graph with enforced
states, dependencies, quality gates, bounded self-healing and session recovery.

v0.3.0 changes where the work and the state live:

- every writing task works in **its own git worktree and branch**; verified
  work is squash-merged into an integration branch and reaches the user's
  branch only by fast-forward;
- **task state lives outside the project** as a snapshot plus a checksummed,
  append-only journal;
- a task has **one writing agent per round**, identified by Claude Code's
  `agent_id`;
- the gates look at the **actual diff** of the task branch.

Claude Code is the only provider; its verified capabilities and limits are in
[CLAUDE-CODE.md](CLAUDE-CODE.md). What is and is not a security boundary is in
[SECURITY.md](../SECURITY.md): worktrees are *isolation of work, not of
access*, and guard hooks are advisory wherever Claude Code's own sandbox is not
enabled.

## Two layers

AgentNexus never calls a model. Claude Code runs the agents; AgentNexus skills
and agent prompts tell it which `agentnexus` commands to call. The split is
explicit:

```
 any directory, natural-language request or /nexus
          │
          ▼
 ┌──────────────────────────┐   main session (your model)
 │ /nexus skill             │   agentnexus detect → ask → init → brief
 └────────────┬─────────────┘
              │ Agent tool
              ▼
 ┌──────────────────────────┐   subagent, model: fable (balanced)
 │ nexus-orchestrator       │   task add … ; task begin → delegate →
 └────────────┬─────────────┘   task finish   (tools: Agent, Bash)
              │ Agent tool (nested), one-line prompt + task packet
              ▼
 ┌──────────────────────────┐   subagents: opus / sonnet / haiku
 │ architect, security,     │   work in .agentnexus/worktrees/<task>
 │ debugger, developer, …   │   (branch agentnexus/<task>)
 └────────────┬─────────────┘
              │ agentnexus task … / hook …
              ▼
 ┌──────────────────────────┐   deterministic (Python, tested)
 │ tasks.py  gates.py       │   - states, transitions, dependencies
 │ state.py  workspace.py   │   - workspaces, integration, gates, limits
 │ cli_flow.py  verify.py   │   - journal, interruption detection, recovery
 └────────────┬─────────────┘
              ▼
   ~/.agentnexus/projects/<id>/   tasks.json · journal.jsonl · metrics.jsonl
   <project>/.agentnexus/         config.json · memory/ · packets/ · worktrees/
   git: agentnexus/<task> ──squash──▶ agentnexus/integration ──ff-only──▶ your branch
```

Anything in the upper boxes can be skipped or done wrongly by the model;
anything in the bottom box cannot be bypassed *through the CLI*. A process that
edits the state files directly bypasses the CLI — the prompts and guard hooks
forbid that and the journal's checksum chain detects careless edits, but
AgentNexus cannot prevent a file write by a process with your permissions.

## Components

```
agentnexus/
├── entry.py            console entry: `hook …` goes straight to hooks.py, everything else to cli.py
├── cli.py              argparse front end: init, install, uninstall, doctor, status, metrics
├── cli_tasks.py        `agentnexus task …` subcommands and exit codes
├── cli_flow.py         `task begin|finish|sync`, `brief`, `integrate`, `workspace`; task packets
├── cli_state.py        `agentnexus state show|check|repair|backup|export|migrate|location`
├── cli_runtime.py      `detect`, `models`, `orchestrator`, `config`, `memory`, `approval`, `sandbox-settings`; review packets
├── hooks.py            hook handlers: guard-bash, guard-write, guard-read, post-agent, stop-failure (light imports)
├── guards.py           guard rules (pure): orchestrator allowlist, writer denylist, session guard, write targets
├── state.py            state directory, project id, journal (append, read, repair, rotate), backups
├── workspace.py        git worktrees, task branches, integration branch, fast-forward apply
├── tasks.py            task model, Board (rules, claims), TaskStore (lock + journal + snapshot)
├── gates.py            quality gates (pure functions)
├── verify.py           runs the verification command, parses failing tests
├── fingerprint.py      content digest of a task's declared files (shared-directory tasks)
├── approvals.py        verifies which model/agent issued a review/approval record (from transcripts)
├── userauth.py         approval passphrase (salted hash under ~/.agentnexus)
├── settings.py         validated quality_gates / workspace / integration / state / self_healing / recovery
├── metrics.py          metrics.jsonl events, transcript import, summaries
├── detect.py           project classification and root discovery (read-only)
├── models.py           static model validation, live `claude -p` probes, quota = unknown
├── profiles.py         economy / balanced / maximum model profiles + validation
├── memory.py           per-project memory (.agentnexus/)
├── manifest.py         install manifest (what we wrote, with SHA-256 hashes)
├── fsutil.py           hashing, atomic writes, file locks, path-containment checks
├── installer.py        plan → apply for install / uninstall (dry-run = plan only)
├── doctor.py           installation inspection, memory / state / workspace health
├── providers/
│   ├── base.py         ProviderAdapter interface + Asset type
│   ├── claude_code.py  the adapter: agent specs (tools, effort, guards), skill frontmatter
│   └── __init__.py     registry
└── templates/claude_code/
    ├── agents/*.md     agent system prompts (bodies only)
    └── skills/*.md     skill instructions (bodies only)
```

### Provider adapters

`ProviderAdapter` declares:

- `name`, `display_name`
- `resolve_target_dir(scope, project_dir, override)` – where assets go
- `render_assets(models)` – returns `Asset(relpath, content)` objects
- `detect()` – read-only check that the tool is present (`claude --version`)

The registry contains only `claude-code`; any other name raises
`UnsupportedProviderError`. The placeholder names `codex` and `gemini-cli` were
removed in v0.3.0, and other providers are not on the roadmap.

### Claude Code assets

| Kind   | Path (relative to the Claude config dir) |
|--------|-------------------------------------------|
| Agents | `agents/nexus-<role>.md` (orchestrator + 8 specialists) |
| Skills | `skills/nexus/SKILL.md` (entry point) and `skills/nexus-<name>/SKILL.md` (10) |
| Manifest | `agentnexus/manifest.json`              |

Everything AgentNexus writes carries the `nexus-` prefix (or is the single
`skills/nexus` entry skill) or lives under `agentnexus/`. It never touches
`settings.json`, `CLAUDE.md`, `commands/`, or any file it did not create.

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
delete an unjournalled identical file. New pending records also contain the
prepared file's device/inode identity; hash equality alone cannot adopt a
racing user's replacement. A retained staging link keeps that inode alive until
the create is committed, preventing inode reuse from authenticating a different
file. Legacy pending records retain their previous
recovery behavior.

Install/uninstall application is serialized by a stable per-target lock outside
the Claude directory. Its conservative Unicode/case key grants no path access;
it can serialize distinct case-sensitive targets too. The manifest's raw digest
is bound to the plan. Publication stages a complete file, records intent, then
uses a no-replace hard link. Updates/removals atomically move the old inode into
private user-state recovery, recheck its digest, and restore a changed file
without clobbering a newly appeared destination. Recovery retains open-editor
writes; existing mode bits are copied to the new staged file. Cross-volume
recovery remains in a hidden sibling on the source volume. These copies are
retained, and their paths are reported; lack of filesystem support stops the
operation. Manifest publication uses the same protocol.

### Uninstallation algorithm

For each manifest entry: remove when the on-disk hash matches the recorded hash;
`preserve` when the user modified it; `missing` when already gone. Empty
`skills/nexus-*` directories created by AgentNexus are removed. The manifest is
deleted at the end. Preserved files are reported and become ordinary user files.
Detached versions remain in recovery; cross-volume sibling recovery can also
keep otherwise empty namespace directories from being pruned.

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

### Project files and task state

`agentnexus init` creates (never overwriting existing files) the project
memory; `init --git` additionally creates a git repository when there is none
and, in an otherwise empty directory only, an empty first commit (it never
commits your files). When it created the repository in such an empty directory
it also sets `integration.apply = auto`, because there is no user work to
protect yet.

```
<project>/.agentnexus/
├── config.json            profile, model_overrides, optional settings sections
├── memory/
│   ├── architecture.md  decisions.md  progress.md  tasks.md  test-results.md
│   └── task-board.md      generated view of the task graph
├── packets/<ID>.md        task packets (generated by `task begin` / `task start`)
├── reviews/<ID>.md        review packets (generated by `task packet` / `task finish`)
├── worktrees/<ID>/        task workspaces (git worktrees); `_integration/` is AgentNexus' own
│   └── .gitignore         "*" — the directory ignores itself; your .gitignore is not touched
└── legacy/                v0.2.x state files after migration (kept, not deleted)

~/.agentnexus/projects/<id>/     <id> = <directory name>-<12 hex of the path hash>
├── project.json           which project path this directory belongs to
├── tasks.json             snapshot (schema 2), rebuildable from the journal
├── journal.jsonl          append-only, one checksummed record per change
├── metrics.jsonl          local event log
├── guard-state.json       trace of guard-hook calls per session
├── tasks.lock  git.lock   OS-level locks
└── backups/               migration and manual backups
```

Memory is plain Markdown so it can be reviewed in diffs. Settings sections in
`config.json` (`quality_gates`, `workspace`, `integration`, `state`,
`self_healing`, `recovery`) are validated strictly — an unknown key or wrong
type is an error, because a mistyped gate setting could otherwise silently
disable a gate.

## Task runtime

### Model

The board holds `next_id` and a list of tasks. Each task has: id (`T-0001`),
title, description, agent role, priority (`low|normal|high|critical`), `kind`
(`change` or `fix`; `fix` is the default for the debugger role), `depends_on`,
`files` (declared write scope), optional `key` (dedupe), `significant` /
`requires_tests` overrides, `session`, `heartbeat_at`, `epoch` (round counter),
`claim` (the writing agent instance of the current round), `workspace`
(`{mode: worktree|shared, path, branch, base, reason, …}`), `attempts[]`,
`evidence[]` (`E-n`, kinds `test`, `baseline`, `review`, `integration`,
`waiver`), `findings[]` (`F-n`) and an append-only `history[]` of state
changes.

### State store

Task state is kept outside the project on purpose: task worktrees are copies of
the project tree, so state inside the tree would exist once per copy, and
`git clean` or an agent's file edit could damage it. This protects the state
from accidents; it is **not tamper-proof** — a process with an unrestricted
shell can write the user directory as well.

`TaskStore.transaction()` does, under an OS-level exclusive lock
(`fcntl.flock` on POSIX, `msvcrt.locking` on Windows; released by the OS if
the process dies): migrate v0.2.x state if present → set a torn journal tail
aside → load → apply the change → **append one record to `journal.jsonl`
(fsync)** → replace the `tasks.json` snapshot atomically (`tempfile` +
`os.replace`). An exception discards the change, except `AttemptLimitError`,
whose failed state is committed before re-raising.

- **Journal records** carry `seq`, `prev` (checksum of the previous record),
  `at`, `op`, `actor` (session and, when known, agent id/type), the changed
  tasks (or a full board as a checkpoint) and `sha`, a SHA-256 over the record.
  The chain ends at the first torn or mismatching line. It detects corruption
  and careless edits; it is not a signature.
- **Recovery.** The snapshot stores the `seq`/`sha` it corresponds to. If it is
  behind or unreadable, the board is rebuilt from the journal; if it is ahead
  (journal lost or cut), the next write re-seeds the journal with a full
  checkpoint. A damaged tail is moved to `journal.corrupt-<time>`, never
  deleted. Past 8 MiB the journal is archived as `journal-<seq>.jsonl` and a
  new one starts with a checkpoint.
- **Migration from v0.2.x.** The first write (or `agentnexus state migrate`)
  validates `.agentnexus/tasks.json`, copies it with `guard-state.json` and
  `metrics.jsonl` to `backups/<time>-legacy-v0.2/`, seeds the journal, moves
  the old files to `.agentnexus/legacy/` and leaves a pointer note
  `.agentnexus/STATE.md`. A corrupt legacy file is not migrated; the error is
  reported instead.
- **Location.** `state.location` is `user` (default) or `project` (state in
  `.agentnexus/`, e.g. when a sandbox forbids writing to the home directory).
  `agentnexus state location user|project` moves it and runs only in your own
  terminal.
- **Commands.** `state show`, `check` (chain intact, snapshot matches),
  `repair`, `backup`, `export`, `migrate`, `location`.

Backups include learning journals and their history/tail files, even without
task state. Relocation stages and flushes all state data, archives older target
data, and publishes the config only after the target is ready. The source is
kept. Task and learning writers acquire the project's stable
`.agentnexus/state-location.lock` before resolving their state directory; the
task/learning locks remain in place during a move. Active tasks or explicit
state environment overrides prevent relocation. A failed copy or publication
keeps the source authoritative; a retry archives any incomplete target data.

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

`completed` is reachable only through `finish` / `complete`, which evaluate the
gates. A pending task whose dependency failed becomes `blocked` automatically
and returns to `pending` when the dependency is reopened; this cascades through
chains (A failed → B and C blocked). Manual blocks stay.

### Dependencies and parallelism

Dependencies must exist and the graph must be acyclic (checked on add, on
`depends` and on load). `ready()` = pending tasks whose dependencies are all
completed, ordered by priority then id. `parallel_batch()` greedily picks ready
tasks whose write scopes overlap neither each other nor any active task.

Write scopes: reviewer, security and researcher are read-only and never
conflict. Other roles (and unassigned tasks) write; their scope is the list of
declared paths, normalised to directory/file prefixes (globs are reduced to the
directory before the first wildcard, i.e. widened). An architect or
documentation task that declares no files is assumed to write only
`.agentnexus/memory`; for other roles an empty scope means "whole project". Two
scopes overlap when one is a path prefix of the other. Starting a task that
would overlap an active one is refused (exit code 6) — also with worktrees,
because overlapping tasks would only move the conflict to integration.

Scheduling compares NFC-normalised, case-folded scope prefixes conservatively.
This may serialize distinct files on case-sensitive volumes. Permission checks
are stricter: a path prefix must match exactly or the actual workspace
filesystem must confirm the alternative spelling names the same object.
Protected-name screening remains conservative and never grants scope access.
Pure gate callers without a filesystem root must use the declared spelling;
CLI calls provide the task's workspace as `scope_root`.

### Task workspaces and integration

```
your branch (e.g. main) ───── never written directly; updated only by `git merge --ff-only`
agentnexus/integration ────── verified tasks, one squash commit each
agentnexus/<task> ─────────── the task's branch, checked out in .agentnexus/worktrees/<task>
```

**Mode.** `workspace.mode` is `auto` (default), `worktree` or `shared`. A task
gets its own worktree when the project is the root of a git repository with at
least one commit, on a branch, without submodules, Git LFS or a sparse
checkout, and the task's declared files have no uncommitted changes. Otherwise
it works in the **shared project directory** as in v0.2.x and the reason is
recorded on the task and printed by `task begin`, `brief` and `doctor`. Tasks
of read-only roles have no workspace; tasks that only write memory notes use
the shared directory. With `workspace.mode = worktree` an unusable repository
is an error instead of a fallback. A shared-directory task is refused while
integrated commits are still waiting to be applied, because it would work
without them.

**Begin.** `agentnexus task begin [ID…]` (no ids: the conflict-free ready
batch) does per task: start it (new round) → make sure `agentnexus/integration`
exists and contains your branch's commits → `git worktree add` the task branch
from the integration tip → link the untracked paths listed in `workspace.link`
(symlink; directory junction on Windows) → for a `fix` with a pinned test
command, run the tests once as the **baseline** → write the task packet.
`task start ID` does the same for one task.

**Finish.** `agentnexus task finish ID…` does per task, stopping at the first
failing step:

1. commit the workspace's content to the task branch (build caches and
   `.agentnexus/` excluded);
2. run the pinned tests in the workspace — unless a passing run of the current
   round already exists for exactly this content;
3. evaluate the quality gates on the task commit and the branch's diff;
4. squash-merge the task branch into `agentnexus/integration` as one commit;
5. if the merged tree differs from the tree that was tested (other work was
   integrated meanwhile), run the tests again on the merged result; a failure
   undoes the merge and is recorded as a failing run;
6. complete the task; with `integration.apply = auto` fast-forward your
   branch; with `workspace.cleanup = on-complete` remove the clean worktree
   (the branch is kept).

`task complete ID` is the same path without step 2. `task verify ID` commits
and runs the tests only.

**Conflicts.** A merge conflict leaves the integration branch as it was and
exits with code 7. `agentnexus task sync ID` merges the integrated work into
the task branch so the implementing agent can resolve it in its workspace.

**Your branch.** `agentnexus integrate` reports how many integrated commits are
waiting; `integrate --apply` runs `git merge --ff-only`. Nothing is forced: if
the fast-forward would touch uncommitted changes, git refuses and nothing
changes. `integration.apply` is `manual` (default) or `auto`.

**Git hygiene.** AgentNexus commits only on `agentnexus/*` branches, with its
own identity (`workspace.commit_name` / `commit_email`), with your git hooks,
signing and fsmonitor disabled for its own commands. Integration operations are
serialised by a lock in the state directory. `agentnexus workspace list` shows
the workspaces; `workspace prune` removes clean ones of completed tasks.

Exit codes of `task`: `0` ok · `1` error · `2` usage · `3` gate failed · `4`
correction limit reached · `5` tests failed · `6` file conflict with a running
task · `7` merge conflict with integrated work.

### Quality gates

`gates.evaluate(task, settings, fingerprint, guards_observed, changed)` returns
one result per gate:

| Gate | Passes when |
|---|---|
| scope | *(task workspaces only)* every path in the task branch's diff against the integration branch lies inside the declared files. The input is the git diff, so changes made with shell commands are seen. Not evaluated for shared-directory tasks. |
| tests | not required, **or** the run of the **current round** that *started last* has `source: executed`, `exit_code: 0`, started after the last correction attempt, used the pinned `test_command` (or, when none is pinned, the same command as the last failing run of the round), and the content fingerprint is the same as when it ran |
| reproduction | *(`kind: fix` with tests required and `require_reproduction_for_fixes`)* an executed failing run (`test` or `baseline`) of the **same command** started before the latest passing run. A non-critical task may instead record `task waive ID --reproduction --reason …`, shown as `[WARN]`; a critical fix cannot waive. |
| review | not required, **or** no unresolved reviewer objection, and the current round has an authenticated `approve` by `reviewer`/`security`/`user` newer than the last correction with a matching fingerprint. Reviewer/security decisions require the named read-only agent's final transcript response bound to project/task/round/content/verdict/session; a relay command alone is insufficient. User approval requires interactive confirmation. Unverified approvals cannot clear objections. Required for priorities in `review_priorities` (default high, critical), for `--significant`, **and whenever the task modifies or deletes an existing test file** (`review_when_tests_change`, patterns in `test_globs`). |
| approval | not critical (`approval_priorities`), **or** the current round's latest verdict by `orchestrator`/`user` is `approve`, newer than the last correction, fingerprint unchanged, and either (a) orchestrator: `verified_runtime_model` is set, is Fable/Opus family, and `issuer_agent_type` is `nexus-orchestrator` or `main-session`; or (b) user: recorded by `task approve` in an interactive terminal. With `require_verified_approval: false` the configured model is accepted and the result says "NOT verified". |
| enforcement | a guard hook **of an agent** left a trace in the task's session since the task was last started. Otherwise `[WARN]`, and for priorities in `enforce_guards_for` (default critical) a failure unless the user approved the task. A main-session skill hook alone does not count. Skipped for read-only roles. |
| findings | no open finding whose severity is in `blocking_severities` |

**Rounds (`epoch`).** Every task has a round counter. `start` (including after
`reopen` or `recover`), every `attempt` and every `changes-requested` verdict
begin a new round; each evidence entry is stamped with the round it belongs to
and the gates look only at the current one. Evidence therefore cannot be
carried across a restart, a correction or a requested change.

**Content fingerprint.** In a task workspace the fingerprint is the **git tree
of the task commit** (all files, no size limit); while the workspace has
uncommitted content the value is unique per call, so evidence taken in that
state matches no commit. Without a workspace it is a hash of the files in the
declared scope (ignoring caches, dependency directories, `.agentnexus`,
`.claude`, `.git`; not taken when a whole-project scope exceeds 5,000 files or
200 MB). Test runs, reviews and approvals store it; completion recomputes it,
and evidence about other content does not count. An unchanged passing run is
reused instead of repeated.

For writing tasks, missing recorded or current fingerprints fail the required
evidence gate. Shared scopes containing a symlink (including an ancestor or
Windows reparse point), unreadable files or exceeded hash limits cannot be
certified: use regular files and a bounded scope. Shared verification hashes
the content both before and after the command; a changed scope is invalidated.
The result is not recorded if its round, session, writer claim, declared files,
agent or workspace changed during execution. Shared completion recomputes the
fingerprint inside the task transaction. These checks do not provide an OS
filesystem lock: an uncooperative process can still race filesystem reads.

Tests are required for developer, debugger, database and unassigned tasks
unless `require_tests` is false or the task says otherwise.

Only AgentNexus creates executed evidence: it resolves the executable, runs the
argument list without a shell, with a timeout, outside the task lock, in the
task's workspace (or the project directory), and then records the result
inside a transaction (re-checking the task state).

Verification output is streamed, with one reader per pipe and a shared raw-byte
quota of 128 MiB. Readers incrementally decode UTF-8/universal newlines, mask
private-key blocks before framing, and redact bounded lines before selecting
the tail and failure IDs. A one-entry per-stream line cache includes pending
secret state; it cannot grow with output history. Per-stream buffers hold at
most one 16,384-character line, 20 bounded tail lines and 50 IDs of at most
512 characters. Larger lines/IDs are omitted and `output_limited` is recorded;
`output_bytes` counts the raw bytes read. Failure IDs retain stdout-then-stderr
order. Ambiguous secrets crossing that boundary cause stderr evidence to be
omitted. A quota, timeout or reader error kills the process tree and returns no
executed evidence. Cleanup waits without calling `communicate()` or allocating
the remaining output. This bounds test-output allocation; Git diff generation
and learning-journal replay have separate memory costs.

Learning notes check task activity, scope and quota inside the learning
transaction and its stable project lock, so task/state writers cannot interleave
between the check and append. Rule approval uses an optimistic digest of the
displayed rule, affected conflict partners and current basis. It releases all
write locks while waiting for input, then compares the digest under the learning
transaction before approval. Changed context is rejected without an approval
event; unrelated rules do not invalidate the decision. Direct Book API callers
can omit the expected digest when there is no earlier interactive view to bind.

### Approval verification

`record_review` stores, for an orchestrator verdict, the task id, the configured
orchestrator model and the session id, with `verified_runtime_model: null`.
`approvals.verify_task_approvals` (run by `task finish`, `task complete`, `task
verify-approval`, and in memory by `task gates`) scans the session's main
transcript and `subagents/agent-*.jsonl` for the assistant message whose
Bash/PowerShell tool call contains `agentnexus task review <ID> --reviewer
orchestrator --verdict <v>`, inside this project (`cwd`), within 15 minutes
before the record. That message's `model` becomes `verified_runtime_model`;
the transcript's `agentType` becomes `issuer_agent_type`. Nothing is inferred
when no such message exists. User approvals are only created by `task approve`,
which requires a TTY, refuses when `CLAUDECODE`/`CLAUDE_CODE_SESSION_ID` is
set, and makes the user type the task id.

Independent reviewer/security decisions use a separate proof. `task packet`
includes one response marker for each verdict: `AGENTNEXUS_REVIEW` followed by
JSON containing `project_id`, `task_id`, `epoch`, `fingerprint` and `verdict`.
The named read-only agent returns exactly one matching marker after its findings,
with `VERDICT: <v>` as the first line of its final response. Verification checks
subagent metadata, model presence, session ID, owning project and the same
15-minute window (5-second clock tolerance). An intermediate tool call, quoted
input, contradictory final verdict or another role's answer is not proof.
One final report ID can bind only one review record within the task transaction.
`review_agent_type`, `review_report_id`, `verified_review`, `review_session` and
`verification_source: claude-code-review-transcript` distinguish this proof from
the still-reported summary and the separate `issuer_agent_type` of a relay.
`task gates` verifies in memory; `verify-approval` and completion persist it.
Existing unverified records need a fresh packet/response or interactive user
approval. Reviewer/security tools remain Read/Grep/Glob; no model call is added.

Project containment uses the nearest initialized AgentNexus root after canonical
task-worktree resolution. A nested initialized project is independent, even if
its path starts with the outer project's path. CLI guards require explicit
`--project-dir` to name the canonical root and prohibit agent `--session`
overrides; implicit subdirectories still work. Write/Edit, approval transcripts
and metric imports enforce the same ownership boundary. Transcript command
matching checks literal project/session overrides and preceding `cd` segments.

### Self-healing

`attempt` appends a correction record; when `len(attempts)` has reached
`max_attempts` the call fails the task (persisted even though the command
exits with an error) and blocks dependants. `record_test` fails the task when
a failing run started after the last attempt and the attempts are exhausted
(single budget: runs that only reproduce a failure cost nothing), and also when
more than `max_attempts` runs failed since the last recorded attempt, so the
loop stays bounded even if no attempt is recorded. The baseline run of a fix
does not count. Timestamps keep microseconds so a run and a correction in the
same second are ordered.

### Ownership and liveness

**Session.** An active task belongs to the session that started it. `verify`,
`attempt`, `finish`, `complete`, `heartbeat` and `move` from a different
session are refused (`OwnershipError`); `heartbeat` never transfers ownership.
A caller with no session id (your own terminal) is not restricted.

**Agent.** All agents inside one Claude Code session share its session id, so
v0.3.0 adds a per-agent claim. Claude Code's hook input carries an `agent_id`
that is unique per agent invocation; the guard hooks of a writing agent bind
the task to it (`Task.claim = {agent_id, agent_type, at, epoch}`) on the
agent's first guarded Bash, Write or Edit call. The task is chosen by, in
order: the task workspace the call targets; the task this agent already holds;
the single unclaimed active task of the session whose role matches the agent.
A second agent instance is refused — a task has **one writer per round**. A new
round (correction attempt, change request, restart), `recover` and `reopen`
release the claim. In addition git itself refuses to check out one branch in
two worktrees.

The claim is enforced by the guard hooks, so it exists only where Claude Code
runs them, and it does not stop an agent's shell from writing into another
workspace (see [SECURITY.md](../SECURITY.md)). The orchestrator's `agentnexus`
calls carry its `agent_id` and `agent_type` (exported by its guard hook), which
the journal records as the `actor` of each change.

Every CLI write on an active task refreshes its heartbeat, test runs refresh it
before the (possibly long) run, and the guard hooks refresh the heartbeat of
the calling session's tasks at most every five minutes. Agents without Bash
therefore do not have to send heartbeats themselves.

### Recovery

`start` records the session id (from `--session`, `$AGENTNEXUS_SESSION` or
`$CLAUDE_CODE_SESSION_ID`) and a heartbeat. `interrupted()` lists active tasks
whose heartbeat is older than `stale_after_minutes`; `active_elsewhere()` lists
tasks of another session with a fresh heartbeat — those may still be running
and are taken over only with `recover --apply --ids … --force`. `recover`
moves tasks to `pending`, clearing the session and the claim but keeping
evidence, findings, attempts, history and the task's workspace record, so the
next start can reuse the task's branch and worktree. `start` refuses completed
tasks and tasks active in another session, which prevents duplicate execution.

## Orchestration layer (Claude Code)

### Entry point and project discovery

`/nexus` runs in the main session. `agentnexus detect` resolves the project
root (nearest ancestor with `.agentnexus/config.json`, never crossing into the
home directory; else the git root; else the directory itself; a path inside
`.agentnexus/worktrees/<task>` resolves to the main project) and classifies it
as `empty`, `new` (only README/LICENSE/… metadata), `existing` (anything else,
any language) or `initialized`. Stack marker files are reported but never drive
the classification. It refuses the home directory and the filesystem root, and
lists existing user Claude configuration (`CLAUDE.md`, agents, skills,
settings) so it is respected.

The skill asks before initialising (`init --git` in an empty or new directory,
plain `init` plus an architecture note written by `nexus-documentation` in an
existing one, before any change), asks you to confirm and pins the test
command, runs `agentnexus brief`, and invokes `nexus-orchestrator` with the
request, the project root and the brief. Afterwards it reports whether
integrated work is waiting and asks before `agentnexus integrate --apply`.

### Orchestrator and model hierarchy

`ORCHESTRATOR_MODELS` gives the orchestrator's model per profile (economy:
sonnet, balanced/maximum: fable); `custom` = balanced + overrides. Its body
gets a mode banner from its configured model: *supreme* (Fable), *fallback*
(Opus), *restricted* (anything else).

The orchestrator is built to spend few turns and little context:

- **two tools**, `Agent` and `Bash` — no Read/Grep/Glob, no Write/Edit; it asks
  `nexus-researcher` when it needs a fact about the code;
- **`effort: medium`** pinned in its frontmatter, independent of the session's
  effort (`nexus-researcher` and `nexus-documentation` have `effort: low`; the
  other agents set none);
- **batched commands**: one Bash call plans and starts (`task add …; task
  begin`), one finishes (`task finish ID…`); `brief` is passed in by the entry
  skill;
- **one-line delegation**: `Task <ID>. Read <packet path> first and follow
  it.` Everything the specialist needs is in the task packet;
- progress notes are appended to `memory/progress.md` by `task finish`, not by
  the orchestrator.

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
| orchestrator | Agent, Bash | `guard-bash orchestrator` (allowlist) |
| architect, documentation | Read, Grep, Glob, Write, Edit | `guard-write`, `guard-read` |
| developer, debugger, database | Read, Grep, Glob, Write, Edit, Bash | `guard-bash writer` (denylist), `guard-write`, `guard-read` |
| reviewer, security | Read, Grep, Glob | none needed: no mutating tool exists |
| researcher | Read, Grep, Glob, WebSearch, WebFetch | none needed |
| main session, while a workflow skill is active | (yours) | `guard-bash session`, `guard-write` in the skill's frontmatter (all skills except the read-only `nexus-status`) |

`guards.py` holds the rules as pure functions; `hooks.py` adapts them to the
hook contract (JSON on stdin; exit 2 + stderr blocks; JSON on stdout rewrites
the tool input). `agentnexus.entry` routes `agentnexus hook …` directly to
`hooks.py` without building the full command-line parser, and `hooks.py`
imports the other modules lazily, because Claude Code starts one process per
guarded tool call.

- **`guard-bash orchestrator` — allowlist, fail closed.** Only orchestration
  subcommands of `agentnexus` (`task …` except `approve`; `memory append`;
  `brief`; `integrate` without `--apply`; `workspace list`; `state
  show|check`; `status`, `doctor`, `detect`, `agents-json`; `metrics
  summary|invocation`; `orchestrator status`; `models check` without
  `--live`), only for its own project, never with a command after `--`; plus
  read-only git and a few read-only utilities. When the hook input has an
  `agent_id` and the command calls `agentnexus`, the hook rewrites the command
  to export `AGENTNEXUS_AGENT_ID` / `AGENTNEXUS_AGENT_TYPE` first; if the
  command consists **only** of `agentnexus` calls (and `echo`/`true`) it also
  returns `permissionDecision: allow`, so orchestration does not stop for
  permission prompts. A command that contains anything else keeps your normal
  permission flow.
- **`guard-bash writer` — denylist, then workspace.** Denies publishing,
  history rewriting, discarding work, deleting outside the task, `sudo`,
  download-to-shell, user-only `agentnexus` commands, setting `AGENTNEXUS_*`
  identity variables, and writes to state files, `.git` internals and
  `.claude/` configuration; inside a task workspace also branch switching and
  `git worktree`. If the agent's task has a workspace, the command is rewritten
  to `cd <workspace> && …` (unless it already starts with a `cd` into the
  workspace or is an `agentnexus` call). No permission decision is returned:
  your permission settings apply unchanged. This is a denylist, **not a
  sandbox** — `python -c …` can still do anything.
- **`guard-write`.** Targets must be inside the project (or the system temp
  directory); never `.git/**`, `.claude/**` or `.agentnexus/**` except
  `memory/*.md` notes — compared case- and Unicode-insensitively and enforced
  even when the project root is unknown; `CLAUDE.md` only when a task lists
  it. A target inside a task workspace must belong to an active task of this
  session and lie in that task's declared files. An agent whose task has a
  workspace is refused when it writes the same path in the main checkout, and
  the message names the correct workspace path. `_integration/` is never
  writable. Shared-directory tasks keep the v0.2.x rule (declared files of the
  agent's task, or of the session's shared tasks).
- **`guard-read`.** For writing agents, on Read, Grep and Glob: paths that
  point into the main checkout are rewritten to the same path in the agent's
  task workspace (a Grep/Glob without a path searches the workspace), so the
  agent sees its own changes and the integrated work it depends on.
  `.agentnexus/` paths (packets, memory notes) are left alone. It **never
  blocks**.
- **`guard-bash session`.** Deliberately narrow, so it does not block what you
  ask for yourself: no user-approval commands (`task approve`, `approval
  set-passphrase|clear`, `state location`), no `AGENTNEXUS_*` identity
  variables, no direct writes to state files.

The orchestrator guard fails closed on unparseable input. The writer guards
fail open on internal errors but still apply the state-file, `.claude/`,
`.git/` and outside-project rules when the task store is unreadable.

The v0.4.0-rc.2 extension compatibility update adds a main-session `guard-write session`
route, keeping the original task-agent route intact. Main custom project notes
do not receive agent task scopes; protected namespaces and transcript-bound
Claude memory exceptions are checked separately. Subagent metadata forces the
inherited hook back through the task-agent path. Session notes neither claim a
task nor count as an observed agent guard.

`extensions.py` provides an ephemeral, bounded metadata catalogue. It reads
project/user skills, legacy commands and installed/enabled plugin records;
neither skill bodies nor MCP secrets enter the catalogue. Fable can query a
small topic list and place an exact ID in a task packet's description. Writing
specialists have Skill plus `guard-skill`, which checks current metadata and
active task identity before invocation. Skill tools, forked contexts and MCP
access do not expand reviewer/Fable permissions or replace existing gates.
See [supported layouts and limits](EXTENSIONS.md).
`agentnexus agents-json` emits the same definitions (tools, effort, hooks) for
`claude --agents`.

Every guard call leaves a per-session trace in `guard-state.json`, labelled
with the guard and the agent type; `guards_observed` — the input of the
*enforcement* gate — counts only labels that carry an agent type.

Which Claude Code mechanisms were found to enforce anything, and where hooks
run, is in
[CLAUDE-CODE.md](CLAUDE-CODE.md#permission-boundaries-what-actually-enforces-what).
Hook behaviour has been observed inside Claude Code on macOS only.

### Metrics hook and isolation

`/nexus` declares a skill-scoped `PostToolUse` hook on the `Agent` tool and a
`Stop` hook (a skill-scoped `SubagentStop` hook registers but does not fire in
Claude Code 2.1.332 — verified live). `agentnexus hook post-agent` derives the
session directory from `transcript_path`, imports only subagents whose
`meta.json` says `finished: true` (a running background agent's partial
transcript would otherwise be frozen by de-duplication), ignores non-`nexus-*`
agents and uninitialised projects, de-duplicates by agent id, and imports a
transcript only if every working directory recorded in it lies inside the
project root. Nested subagents (orchestrator → specialists) are in the same
directory and are imported too. It always exits 0.

### Project commands for agents without tools

- **Task packet** — `.agentnexus/packets/<ID>.md`, written by `task begin` /
  `task start`: what to do, the files the task may change, where to work (the
  workspace path and branch, or the shared directory with the reason), the
  test command, for a fix whether a failing run is already recorded, earlier
  attempts, open findings and the tail of the last failing run.
- **Review packet** — `.agentnexus/reviews/<ID>.md`, written by `agentnexus
  task packet <ID>` and by `task finish` when the review gate is what failed: the
  changed files and diff of the task branch against the integrated state
  (external diff drivers and textconv disabled), existing test files that were
  changed or deleted, the round's test evidence, open findings and the content
  id reviewed. Read-only reviewers read that file, so diffs do not pass
  through the orchestrator's context.
- `agentnexus memory append progress|decisions|test-results --text …` — a
  locked, atomic append with a UTC heading.
- `agentnexus config test-command -- <cmd>` pins the only command the tests
  gate accepts; `agentnexus config set integration.apply|workspace.mode|
  workspace.cleanup VALUE` changes one setting. Both are reserved for the user
  and the entry skill; the agent guards deny them. Every change is logged as a
  `config_changed` metrics event.

## Agent team review (v0.2.1)

This review was written for v0.2.1 and is kept as recorded. Reviewed against
the tool lists and gates rather than the role names:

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

**Recommendation of that review — smallest effective team:** orchestrator,
developer, reviewer, researcher (4), plus debugger as the fifth for its
stronger model and the attempt loop; architect and security optional; fold
`database` into developer.

**Decision: the nine agents are kept.** This is the project owner's decision
and it holds for v0.3.0: the team is not consolidated without measurements
showing that quality is preserved (see [ROADMAP.md](../ROADMAP.md), "Will not
do", and `docs/plans/V0.3.0_ARCHITECTURE.md` §14). The differences that v0.3.0
did add between the roles are in the CLI, not in the team size: `debugger`
tasks default to `kind: fix`, and `researcher` and `documentation` run with
`effort: low`.

## Status and doctor

Both resolve the targets to inspect: `--claude-dir` (explicit), a single
`--scope`, or by default **both** the user dir and `<project>/.claude`.
`inspect_target` reports installed version/profile/models, agent and skill
names, missing and user-modified managed files and out-of-namespace manifest
entries. The effective installation is the project one when present (it takes
precedence in Claude Code). `memory_health` covers memory files, config and
settings validity, the task store, task counts, interrupted tasks, unreadable
metric lines and, since v0.3.0:

- **task-state** — location and directory, whether it is writable, journal
  position, chain or snapshot problems, v0.2.x state waiting for migration;
- **workspace** — "one git worktree per task" or the shared project directory
  with its reason, and integrated commits not yet applied to your branch.

Neither command writes anything.

## Metrics

`metrics.jsonl` lives in the state directory and is append-only (`O_APPEND`,
one write per line). Events: `task_started`, `task_completed`, `task_failed`, `verification`,
`agent_invocation` (from a transcript), `agent_invocation_reported`,
`agent_failure`, `api_failure`, `config_changed`, `orchestrator_switch`.

`import-session` reads `<session>/subagents/agent-*.jsonl` and the matching
`agent-*.meta.json` (`agentType`). Assistant messages are de-duplicated by
message id (Claude Code writes one line per content block with the same
usage), then models and the four token counters are summed. Missing usage
stays `null`. Already-imported agent ids are skipped. Only `nexus-*` agents are
imported unless `--all-agents` is given. This format is an internal Claude Code
detail, so the importer is tolerant and the limitation is documented.

## Learning journal views (unreleased)

The learning engine remains an append-only event layer separate from gates.
Journal format 2 supports full initial rules, rule deltas and checkpoints.
`LearningStore.load()` streams the active chain into current facts and exposes
history lazily; it does not cache a view independently of the journal. Version 1
records still replay. New writers do not repeat a growing evidence list at every
update. A checkpoint links to the previous segment's SHA/sequence, retains its
archive, and atomically replaces the active file without a missing-file window.

The record/byte rotation policy amortizes snapshot cost against appended bytes.
Packet selection checks the active chain and immediate anchor; full `learn
doctor` replay also checks archive chains and checkpoint state equivalence.
Inspect streams only one rule's metadata, rollback streams its previous distinct
state, and repair copies damaged tails in chunks. Working memory scales with
current facts and the active segment; explicit full history materialization and
retained disk history still grow. Backup/relocation include all referenced and
recovery segments. See [LEARNING.md](LEARNING.md) for format compatibility:
older writers must not share a format 2 store.

## Security model

The full list of boundaries, their strength and their known gaps is in
[SECURITY.md](../SECURITY.md). In short:

- Task workspaces are isolation of work, not of access; guard hooks are
  coordination and advisory; task state is not tamper-proof. File-system
  confinement is Claude Code's own sandbox (not available on native Windows),
  which AgentNexus never configures for you.
- No network access, no telemetry, no reading of environment secrets.
- `doctor` runs only `claude --version` (with a timeout, no shell).
- Every write path is resolved and checked to stay inside the target directory;
  symlinks at target paths are refused.
- Your branch is changed only by `git merge --ff-only`; AgentNexus never
  pushes and never commits your files.
- AgentNexus never adds `--dangerously-skip-permissions` or edits permission
  settings. The only permission decision a hook returns is `allow` for
  orchestrator commands that consist solely of allow-listed `agentnexus` calls.

## Known limitations

- Only Claude Code is supported; other providers are not planned.
- Orchestration quality depends on the models following the prompts; the CLI
  can only enforce rules on what is recorded through it.
- Guard hooks depend on Claude Code running them: not in `claude -p` with
  project-level agent files. Hooks and agents have run inside Claude Code on
  macOS only; Claude Code behaviour on Linux and Windows is not verified (the
  CLI, git and file handling are exercised there by CI — see PLATFORMS.md).
- A writing agent's Bash is not confined: the writer guard is a denylist, the
  `cd <workspace>` rewrite only sets the starting directory, and the scope gate
  sees only what ends up in the task branch — not files written outside the
  workspace.
- Shared-directory tasks (no usable git repository, or uncommitted changes in
  the task's files) are not isolated from each other and have no scope gate.
- Under Claude Code's sandbox the state directory must be writable for the
  `agentnexus` command and is therefore writable for agents too. A state store
  that sandboxed agents cannot write is designed but not implemented.
- Finding records and review summaries remain *reported* by the CLI caller.
  Required reviewer/security verdicts now need independent final-response proof;
  missing identity evidence fails closed. AgentNexus executes tests and verifies
  transcript structure; it does not prove the semantic quality of a review.
- The reproduction gate shows that *a* test failed before the fix, not that it
  tested the reported bug.
- The interactive user approval can be forged by a process that detaches
  itself from the Claude Code process tree and drives a pseudo-terminal;
  approval verification relies on transcript files that a local process could
  forge. Neither is cryptographic.
- Repositories with submodules, Git LFS or sparse checkouts fall back to the
  shared directory.
- Fable's usage limit cannot be detected in advance or switched automatically;
  the fallback is a manual (but safe and deterministic) command.
- Natural-language activation of `/nexus` is Claude's choice, not guaranteed.
- Token and runtime-model metrics depend on an undocumented transcript format
  and are imported on request or by the `/nexus` hook, not live.
- Free-form memory files (`progress.md`, `decisions.md`) have no structured
  query layer.
- Model aliases are resolved by Claude Code, not by AgentNexus; availability of a
  model depends on the user's plan.
