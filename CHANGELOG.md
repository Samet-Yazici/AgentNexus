# Changelog

## 0.4.0rc2 — 2026-12-01 — User skill/plugin compatibility

- Separate main-session Write/Edit handling from task-agent scopes. Custom
  project notes/checkpoints and transcript-bound Claude auto memory coexist
  with Nexus. Managed state, git/configuration and other projects stay protected;
  inherited subagent hooks retain task scope and claim checks.
- Add a bounded, read-only `extensions list` catalogue for local/user skills,
  legacy commands and installed, explicitly enabled plugin metadata. No eager skill-body
  loading, persistent index, installer, network or model call in the catalogue.
- Writing specialists gain Skill with a fail-closed invocation guard: current
  actor/task, current metadata, inline/model-invocable skill, no new skill hooks.
  Fable and read-only reviewers keep their tool boundaries. Forked/user-only
  skills and MCP-only capabilities require main-session handling.
- Runtime prompts reuse selected capability IDs without copying every plugin
  body or starting another orchestrator. Paid/external side effects still need
  user authorization. Existing installs need regenerated managed assets from
  the updated runtime (`agentnexus install --scope user`).
- Updated Windows pilot: 31 offline checks include custom checkpoint preservation,
  transcript-bound memory, project/state isolation, enabled plugin discovery and
  task-bound Skill invocation. Live Claude/model calls remain disabled.
- Local acceptance: 1070 deterministic tests passed; 27 live tests skipped.

## 0.4.0rc1 — 2026-12-01 — Project-based learning and audit fixes

GitHub pre-release `v0.4.0-rc.1`; not on PyPI. Includes the learning engine and
the privacy, evidence, isolation, concurrency and storage fixes below.
Details: [docs/LEARNING.md](docs/LEARNING.md).

### Distribution

- Versioned wheel, source archive and Windows pilot ZIP with SHA-256 checksums.
- The Windows pilot includes an offline check using a temporary home, Git
  repository and Python environment. It never calls a model or edits real
  Claude settings. Build it with `scripts/build_windows_pilot.py`.
- Live Claude agent behaviour on Windows/Linux remains unverified. See
  [platform evidence](docs/PLATFORMS.md) for executed checks.

### Fixed — release platform checks

- The oversized private-key regression generates its full payload in a child
  script, preserving the secrecy assertions without exceeding Windows'
  environment-variable limit.
- Consecutive identical complete output lines are processed as a group after
  secret context stabilizes. Tail, failure-ID limits and secret masking retain
  their incremental behaviour; memory and timeout thresholds are unchanged.
- Seven additional regression cases cover repeated-line work and equivalence
  for pending credentials, blank lines, oversized lines, PEM and failure limits.

### Fixed — installation races and learning journal growth (2026-12-01)

- Per-target install/uninstall locks include conservative case/Unicode aliases;
  stale manifests require a new plan. Fully staged files are published without
  replacing an existing destination. Updates/removals retain the detached inode
  for recovery, including edits made through an open handle. Manifest writes
  use the same guarded publication. Interrupted creates record inode identity
  as well as intent, so an identical racing user file is not adopted.
- Recovery is kept under the user state directory; different-volume recovery
  stays beside the original file. Recovery data is never automatically deleted.
  Filesystems without the required hard-link operation fail closed.
- Learning journal format 2 stores rule deltas and archive-linked checkpoints;
  format 1 history remains readable. Normal loads keep current facts, not all
  historical copies. History/rollback are lazy, doctor streams and verifies the
  archive chain and checkpoint state, and backup/move retain every segment.
- Rotation amortizes checkpoints against new data (256 records or 8 MiB, with
  at least a checkpoint's worth of new bytes). Old history is archived, not
  erased. Journal tail lookup grows its window gradually; repair streams tails.
- Format 2 needs the updated learning runtime; older writers must not share
  its store. Unknown future formats fail closed. No new runtime dependency.

### Fixed — bounded test output and learning races (2026-12-01)

- Verification drains stdout/stderr concurrently into bounded buffers instead
  of collecting the whole output. UTF-8 and CRLF decoding are incremental;
  private-key and multiline credential masking precedes tail truncation.
  Repeated-line processing uses a one-entry cache that includes secret context.
- Combined raw output over 128 MiB terminates the process tree and raises a
  verification error; it never creates passing evidence. Lines over 16,384
  decoded characters are omitted, parsed test IDs over 512 characters are
  skipped, and at most 50 IDs / 20 tail lines / 3,000 tail characters are kept.
  Evidence records `output_bytes` and `output_limited`; ambiguous secrets
  continuing from stdout into stderr cause stderr evidence to be omitted.
- Agent-note quota, active task state and scope are checked inside the same
  learning transaction and stable project lock as the write. Twenty competing
  requests cannot bypass the existing three-note limit.
- Interactive rule approval checks the displayed rule, its conflict partners
  and dependency/file-presence basis again under the write lock. Changed
  context aborts approval; unrelated rules do not invalidate it.

### Fixed — independent review identity and project isolation (2026-11-30)

- Required reviewer/security approval now fails closed without the named
  read-only agent's final transcript decision. The packet's response marker
  binds the decision to project, task, round, content fingerprint and verdict;
  the transcript also binds it to the recorded session. A relay command alone
  is insufficient. One report verifies one record; unverified approvals cannot
  clear an earlier objection. Interactive user approval remains available.
- CLI guards and Write/Edit reject nested independent projects, even within
  a broad task scope. Genuine subdirectories and task worktrees remain valid.
  Agents cannot override `--session` or `CLAUDE_CODE_SESSION_ID`.
- Approval and metric transcript imports enforce the same project boundary;
  approval matching also checks explicit project/session options and `cd`.
- Existing unverified reviews need a fresh packet and independent response,
  or interactive user approval. No existing evidence is silently upgraded.

### Fixed — Unicode scopes and learning state lifecycle (2026-11-30)

- NFC/NFD-equivalent paths now conflict in task scheduling. Write guards and
  scope gates accept a differently spelled prefix only when the filesystem
  confirms it is the same object; case folding alone grants no permission.
- State backups include learning journals, rule/decision history and damaged
  tails, including projects with learning but no tasks. Lock files are excluded.
- State relocation stages data before publishing its new location, preserves
  the source, archives stale destination data and keeps lock files in place.
  Task and learning writers share a stable project lock and resolve the active
  directory after acquiring it. Existing LearningStore objects follow moves.
- Relocation refuses active tasks and state-location environment overrides.
  Copy/publication failures keep the previous location authoritative.

### Fixed — privacy and verification evidence (2026-11-30)

- Oversized learning input is discarded without storing its text or digest;
  user decision reasons are screened before being saved.
- Failing test identifiers are redacted before entering task state or memory.
  Multiline secrets are redacted before the output tail is truncated.
- Shared-directory verification compares content before and after the run.
  Results cannot be recorded into a changed round, owner, claim, scope or
  workspace. Shared completion checks content again under the task lock.
- Missing content fingerprints block required evidence instead of silently
  bypassing freshness checks. Shared scopes containing symlinks or Windows
  reparse points cannot be certified; narrow the scope to regular task files.
- Learning red-green evidence requires an executed failure of the same command
  before a current passing run; changed-during-test results do not qualify.

### Added

- **Learning engine** (`learning.py`, no model calls): every project keeps an
  append-only, checksummed learning journal next to its task state. Candidates
  are recorded from task evidence — a failing run followed by a passing run,
  the same failure seen again in another task, findings closed by a corrective
  task, agent notes, user corrections — each with project, tasks, source,
  evidence, commit, file scope, a confidence score and a lifecycle state
  (candidate, verified, active, conflicting, invalid, archived).
- **Deterministic confidence** with a printed calculation (`learn inspect`).
  Passing tests alone never verify a rule.
- **Delivery in the task packet**: only active rules that concern the task's
  files, ranked, within `learning.packet_budget_tokens` (300) and
  `learning.max_rules_per_packet` (6). Nothing is added to the orchestrator
  prompt.
- **Duplicates and contradictions** are detected; rules resting on changed
  dependency manifests or removed files are revalidated.
- `agentnexus learn status | list | show | inspect | approve | reject | disable
  | rollback | export | doctor`, plus `learn note` (agents and the main session
  record candidates) and `learn add` (your own rule). `approve`, `reject`,
  `disable`, `rollback`, `add`, `export --out` and `doctor --repair` work only
  in your own terminal.
- Settings `learning.enabled`, `learning.auto_activate`,
  `learning.auto_activate_agent_text`, `learning.packet_budget_tokens`,
  `learning.max_rules_per_packet` (`config set`).

### Safety decisions

- Rules are advice: gates, approvals and guards never read the journal.
- Text written by a model (agent notes, finding summaries) is never delivered
  before the user approved it. Engine-generated rules and user corrections with
  a file scope and no sensitive topic activate by themselves.
- Candidate text and file scope are normalised and screened; harmful candidates
  are kept as `invalid` and cannot be activated; candidates that look like
  secrets or personal data are not stored.
- Only the main session can record a user correction (its guard hook marks the
  call); records of another project are never delivered.

### Changed (affects all commands)

- **Abbreviated option names are no longer accepted** (`--appl` for `--apply`,
  `--project-d` for `--project-dir` …). Guard hooks look for the full option
  names; argparse's prefix matching was a way around those checks — also for
  options that exist in 0.3.0 (`integrate --apply`, `--project-dir`,
  `models check --live`).
- Writing agents may not pass a `--project-dir` outside their project, or `cd`
  to another project before an `agentnexus` command.
- The guard hook of writing agents now passes the agent's identity
  (`AGENTNEXUS_AGENT_ID`, `AGENTNEXUS_AGENT_TYPE`) to `agentnexus` commands, as
  the orchestrator's hook already did.
- `config set learning.*` works only in the user's own terminal.

## 0.3.0 — unreleased (private beta) — Isolation, ownership, performance, platforms

Claude Code remains the only provider. The nine agents and eleven skills stay.
Design background: `docs/plans/V0.3.0_ARCHITECTURE.md` (this release
implements its workspace, state, ownership and gate parts; the sandbox-
protected state store and hook-recorded reviews are **not** implemented).

### Task workspaces and integration

- **One git worktree and branch per task** (`.agentnexus/worktrees/<task>`,
  branch `agentnexus/<task>`), created from the integrated state when the task
  begins. Agents no longer write into one shared checkout.
- **Controlled integration.** A verified task is squash-merged into
  `agentnexus/integration` as one commit by a dedicated identity
  (`AgentNexus <agentnexus@users.noreply.invalid>`); if the merged content
  differs from what was tested, the pinned tests run again on the merged
  result and a failing merge is undone. Merge conflicts stop with exit code 7;
  `task sync` brings the integrated work into the task branch for resolution.
- **Your branch moves only by fast-forward**, either with `agentnexus
  integrate --apply` or automatically with `integration.apply = auto`.
  Uncommitted changes are never overwritten: workspaces are created from
  commits, a task whose files are dirty works in the project directory instead
  (and says so), and git refuses a fast-forward that would touch local changes.
- Without a usable git repository (none, no commit, detached HEAD, submodules,
  LFS, sparse checkout) tasks work in the shared project directory as in
  v0.2.x; every report names the reason.
- `init --git` creates a repository (and, in an empty directory only, an empty
  first commit) so that new projects get workspaces from the start.

### Task state

- **State lives outside the project** by default:
  `~/.agentnexus/projects/<id>/` with a snapshot and a checksummed append-only
  journal. Crash at any point is recovered from the journal; a torn or damaged
  tail is set aside, never deleted.
- `state show|check|repair|backup|export|migrate|location`. v0.2.x state is
  validated, backed up and migrated by the first task command; the old files
  move to `.agentnexus/legacy/`.
- `state.location = project` keeps the state in `.agentnexus/` (for example
  under a sandbox that forbids writing to the home directory).

### Ownership

- **One writing agent per task and round.** The claim is bound to Claude
  Code's `agent_id`, taken from the hook input; a second agent instance is
  refused. A new round (correction attempt, change request, restart) releases
  the claim. The journal records the session of every change and, for the
  orchestrator's commands, the agent that ran them; the claim records the
  writing agent.
- Widening the declared files of an active task (`task scope`) is limited to
  the session that runs the task.

### Quality gates

- **scope** — the task branch's actual diff must lie inside the declared
  files. It sees changes made with shell commands, which the per-call write
  guard cannot.
- **reproduction** — bug fixes (`--kind fix`, default for the debugger role)
  need a failing run of the same test command before the passing one. The
  baseline run is recorded automatically when the task begins. A non-critical
  task can record a waiver, shown as `[WARN]`.
- **review** is also required when a task changes or deletes an existing test
  file.
- Evidence is bound to the git tree of the task commit; an unchanged passing
  run is reused instead of repeated.
- `task depends <ID>` without arguments is now an error (`--clear` removes
  dependencies).

### Performance

- **Batched lifecycle**: `task begin` (start the ready batch: workspaces,
  baseline, packets) and `task finish` (commit, test, gates, integrate,
  complete) replace six to eight separate orchestrator turns; `brief` gives
  the orchestrator one compact snapshot, passed in by the entry skill.
- **Task packets**: the orchestrator's delegation prompt is one line; the
  specialist reads a generated packet file.
- Orchestrator: prompt 10.2 KB → 7.1 KB, tools reduced to Agent and Bash,
  reasoning effort pinned to `medium` (independent of the session's effort),
  progress notes written by the CLI.
- **Hook latency** 50 ms → 33 ms per guarded tool call (light entry path that
  does not load the full CLI).
- Measured on the same scenarios (single runs, Claude Code 2.1.332; see
  `AGENTNEXUS_TECHNICAL_HANDOVER.md` for the full table): orchestrator output
  tokens −68 %, cache-read tokens −59 %, cost −39 %, wall time −31 % on the
  parallel-modules scenario.

### Enforcement

- Main-session skills carry a narrow guard hook (no user-approval commands, no
  direct state edits); a skill hook alone no longer counts as "guards
  observed".
- Writing agents' shell commands run in their task workspace; their reads are
  pointed at it; writes to the main checkout are refused with the correct
  path. Branch switching inside a workspace is refused.
- Orchestrator commands that consist only of `agentnexus` calls are approved
  by the guard hook that allow-listed them; nothing else is auto-approved.
- New `config set` (user only) for `integration.apply`, `workspace.mode`,
  `workspace.cleanup`.

### Claude Desktop compatibility

A real project built in the Claude desktop app (macOS, orchestrator on
`claude-fable-5-1`, eleven tasks) exposed the defects below. All are fixed with
regression tests modelled on that session (`tests/test_desktop.py`,
`tests/test_approvals.py`).

- **Approval verification (P0).** The orchestrator recorded the reviewer's,
  the security reviewer's and its own verdict in one chained shell command.
  Verification bound one record to one *tool call*, so the first record used
  the call up and the orchestrator's approval stayed unverified — the user had
  to approve in a terminal. The binding unit is now the single command inside
  the call (`<transcript>:<call id>#<position>`): each `task review` command
  still verifies exactly one record, so replay protection is unchanged, and a
  verified Fable or Opus approval completes a critical task without manual
  steps. Records verified by older versions keep blocking reuse of their
  command.
- **Approval instructions.** When the user's own approval really is needed,
  the gate and `task finish` print the full command with `--project-dir` and
  say that it must be run in a terminal application outside Claude (the
  desktop app's terminal panel and `!` commands run inside Claude and are
  refused).
- **Project memory (P0).** `test-results.md` received nothing and
  `architecture.md` stayed a template, because writing them was left to agents.
  The CLI now appends every test run (task, result, duration, command, failing
  test names — never test output) and rewrites a generated block in
  `architecture.md` (layout, test command, workspace mode, what each completed
  task changed) when tasks begin and complete. Text outside the generated
  block is preserved. Memory notes are never committed by AgentNexus.
- **Findings of completed tasks.** `task add --fixes T-0001:F-3` links a
  corrective task to a finding; the finding is closed, with that task's test
  and commit as evidence, when the corrective task passes its gates.
  `task resolve … --by <task>` does the same for an already completed
  corrective task. Without such evidence a finding of a completed task cannot
  be closed; the original task's evidence and approvals are not touched.
- **Background orchestrator.** The desktop app starts the orchestrator as a
  background agent. Skills no longer assume foreground execution and never
  start a second orchestrator; `task begin` refuses to hand out a task that an
  agent already works on in the current round (exit 6); `brief` shows who
  holds each active task.
- **Temporary workspaces.** `detect` and `brief` report a Claude Desktop
  scratch workspace or a system temporary directory. `init` refuses to create
  a project in a Desktop scratch workspace without `--allow-temporary`;
  `/nexus` explains the risk and lets the user choose a permanent directory.
  Nothing is moved or deleted.
- **Metrics.** `metrics summary` reports model calls, input, output,
  cache-read and cache-write tokens and agent time separately, with totals;
  cost and remaining quota are stated as unknown.

### Claude Code's sandbox

- Measured in a live session: the sandbox blocks writes below
  `.git/worktrees/` (even when allowed explicitly), so task worktrees cannot
  be created there and the first sandboxed run left its task unstarted.
  AgentNexus now probes this when a task begins and falls back to the project
  directory with a stated reason; `workspace.mode = worktree` (forced) reports
  an error instead.
- The printed sandbox profile also denies writing `.git/config`.

### Pre-release security review

An independent review of the v0.3.0 code found seven defects; all are fixed,
each with a regression test.

- **High** — if the integration worktree directory was replaced by a symbolic
  link to the main checkout (possible with an agent's shell), AgentNexus' own
  `reset --hard` / `clean` ran in the user's checkout and destroyed uncommitted
  work. Every destructive or committing git operation now first verifies that
  its directory is AgentNexus' own linked worktree on the expected branch.
- **High** — moving the state location back and forth (`state location`)
  replayed an old journal left at the destination and silently dropped tasks
  added in between. The destination's old copy is now archived first.
- **Medium** — an agent that already worked on one task could claim a second
  one by writing into its workspace, locking out that task's own agent.
- **Medium** — evidence was bound to the content found *after* the test run;
  it is now bound to the commit that was tested, and exactly that commit is
  merged.
- **Medium** — the printed sandbox profile left `.git/config` writable.
- **Low** — a failure while completing a task (other than a gate) left the
  merge commit on the integration branch.
- A crash right after a journal rotation could prefer the older snapshot.
- Linked dependency directories are unlinked before any clean or removal, so
  that a directory junction can never lead a deletion into the real directory.
- Known and documented, not changed: tests run in the task workspace, where
  untracked and ignored files also exist (SECURITY.md).

### Platforms

- GitHub Actions matrix executed and green: Windows Server 2022 / 2025 and
  Windows 11 ARM64, macOS Intel and Apple Silicon, Ubuntu 22.04 / 24.04 (x64
  and ARM64), Debian 12 / 13, Fedora; Python 3.10–3.13. The first run found
  five Windows-only failures, all in the tests (path separators, text
  encoding, shell quoting), none in the product.

### Removed

- Placeholder provider names (`codex`, `gemini-cli`); other providers are no
  longer on the roadmap.

### Not in this release

- A state store that sandboxed agents cannot write; review verdicts recorded
  from the harness instead of being typed by the orchestrator; a recorded
  strength for user approvals. See ROADMAP.md.
- Claude Code behaviour on Linux and Windows is unverified: only the CLI, git
  and file handling were executed there.

## 0.2.1 — unreleased — Stability, security and release preparation

No new providers and no new agents. This release fixes defects found by a
baseline audit, two independent reviews (security; architecture/concurrency)
and live experiments against Claude Code 2.1.332.

### Security and integrity

- **Approvals are verified, not assumed.** A critical approval by the
  orchestrator counts only when the Claude Code session transcript shows which
  model and agent issued the approving command; each record stores configured
  model, verified runtime model, verification source and time, issuer agent
  type and tool-call id, and task id. Unverified approvals fail the gate with
  an explanation. Each tool call verifies at most one record (no replay); the
  command is parsed positionally and must start with `agentnexus`.
- **User approval is interactive only:** `agentnexus task approve` (TTY,
  outside Claude Code, no Claude Code ancestor process, task id typed, cancelled
  if the task changes meanwhile). `task review --reviewer user` is rejected.
- **Evidence is bound to the code.** Tasks have rounds (`epoch`) and every test
  run, review and approval stores a content fingerprint of the task's declared
  files; evidence from an earlier round or older than the files does not count.
- **Review agents are read-only by tool restriction:** `nexus-reviewer` and
  `nexus-security` no longer have Bash (a `Bash(pattern)` entry in `tools` was
  found not to restrict anything, and `permissionMode` is overridden by the
  parent session).
- **Guard hooks** (`PreToolUse` in agent frontmatter): Bash allowlist for the
  orchestrator (own project, orchestration subcommands, read-only commands),
  destructive-command denylist for writing agents, and Write/Edit target
  checks (`.agentnexus` state, `.claude/`, `.git/`, outside-project, declared
  scope of the session's running tasks). `agentnexus agents-json` exports the
  same definitions for `claude --agents`.
- `task verify` refuses any command other than a pinned
  `quality_gates.test_command`; new `agentnexus config test-command`; without a
  pin, the passing run must use the failing run's command.
- Review gate: reviews only while the task is active; a reviewer who requested
  changes must approve again; a review record written by the implementing agent
  is rejected when the transcript shows it.
- Session ownership: an active task can be changed only by its session;
  `heartbeat` no longer transfers ownership; a live task of another session (or
  any live task, for a caller without a session) is taken over only with
  `--force`.
- A task that exhausted its correction budget can be reopened only by the user;
  a passing run no longer resets the failing-run bound.
- Scope globs that would silently mean "whole project" (`*.md`) are rejected.
- Secrets are masked in stored test output; the test command runs in its own
  process group and the whole tree is killed on timeout.

### Fixed

- Specialist agent prompts still tracked tasks in `tasks.md` and ignored the
  task runtime (v0.2.0 updated the skills only).
- An interrupted install left files that the next install treated as
  conflicts; installs now journal each write (`pending`) and resume cleanly.
  Pre-existing identical files are never adopted.
- Concurrent metrics hooks could record the same subagent twice (now locked);
  unfinished subagents are skipped or imported as `partial`.
- Running tasks appeared "interrupted" after 30 minutes without an explicit
  heartbeat; every CLI write and the guard hooks now refresh it.
- Hook input was read in the console code page (broke non-ASCII paths on
  Windows); `--json` output could contain invalid escapes on non-UTF-8 consoles.
- `--project-dir` now defaults to the nearest AgentNexus project above the
  current directory; blocking cascades are unchanged.
- Prompt dead ends: the scan was delegated to an agent that cannot write, the
  restricted-mode banner suggested a rejected command, out-of-scope findings
  were recorded below the blocking severity.

### Added

- `agentnexus task approve | verify-approval | scope | packet`,
  `agentnexus orchestrator fallback | restore`, `agentnexus config show |
  test-command`, `agentnexus memory append`, `agentnexus agents-json`,
  `agentnexus hook guard-bash | guard-write | stop-failure`.
- `orchestrator status` lists recorded API failures (`StopFailure` hook, failed
  Agent results) and approvals given by a fallback model. Quota remains
  "unknown".
- `doctor`: CLI on `PATH`, Claude Code version vs. the verified one, outdated
  installation, unpinned test command, where guard hooks are active.
- Docs: `docs/PLATFORMS.md`, `docs/TROUBLESHOOTING.md`,
  `AGENTNEXUS_TECHNICAL_HANDOVER.md`; CI matrix for macOS (arm64, Intel),
  Ubuntu (x86-64, arm64), Windows (2022, 2025, 11 arm64), Debian and Fedora
  containers — defined, **not yet executed**.

### Changed behaviour to be aware of

- An approval recorded with `--reviewer user`, an orchestrator approval without
  transcript evidence, and tests/reviews from before a restart no longer
  satisfy the gates. Three v0.2.0 tests that encoded the weaker behaviour were
  rewritten to the stricter one; none was removed.
- `nexus-reviewer`/`nexus-security` cannot run commands; the orchestrator gives
  them a review packet (`agentnexus task packet`).
- The orchestrator can no longer run `agentnexus task verify -- <command>`.
- Conflict exit code is 6; `orchestrator use` exits 8 while tasks are active.

### Added during final validation

- **Enforcement gate:** guard hooks leave a per-session trace; when none is
  found the result says so, and critical tasks then complete only with the
  user's approval (`quality_gates.enforce_guards_for`).
- **Approval passphrase** (`agentnexus approval set-passphrase`): a knowledge
  factor for `task approve`; `quality_gates.require_approval_passphrase`.
- `agentnexus sandbox-settings`: a Claude Code sandbox profile to pass with
  `claude --settings`; never written to settings.
- Entry-skill description covers new projects in empty directories.

### Verification record

- Final validation (2026-11-27): real user-scope installation (472 existing
  files unchanged), real user workflow with only the global install, hook
  matrix, sandbox tests and part of the live suite — see
  `AGENTNEXUS_TECHNICAL_HANDOVER.md` section 9, including what was **not** run.
- Deterministic suite: 560 passed, 23 live tests skipped (macOS 27 arm64,
  Python 3.13.9), inside and outside a Claude Code environment.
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
