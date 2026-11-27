# AgentNexus on Claude Code

Claude Code is AgentNexus' only provider. Everything below was checked against
**Claude Code 2.1.332**: by reading the official documentation
(code.claude.com/docs) and, where marked *live*, by running the real CLI on an
authenticated account.

**Platform scope.** All live observations were made on **macOS**. Claude Code
behaviour on Linux and Windows has **not** been verified — in particular how
hooks are executed there (which shell runs them, whether rewritten commands
behave the same). CI exercises only the `agentnexus` CLI, git and file handling
on those platforms.

Rows marked *v0.2.1* were measured during the v0.2.1 validation on the same
Claude Code version and have not been repeated for v0.3.0.

## Native mechanisms used

| Need | Mechanism AgentNexus uses | Verified |
|---|---|---|
| Specialist agents | Subagent files `agents/nexus-*.md` with `name`, `description`, `tools`, `model`, optional `effort` and `hooks` frontmatter | docs + live |
| Model per agent | `model:` = `fable`, `opus`, `sonnet`, `haiku`, `inherit` or a full id | docs; all four aliases live |
| Reasoning effort per agent | `effort:` in the agent definition — `medium` for the orchestrator, `low` for researcher and documentation | verified on 2.1.332, macOS: the effort is honoured and the hook input reports the level |
| Orchestrator delegating to specialists | Nested subagents: `nexus-orchestrator` has the `Agent` tool; nesting is allowed up to three layers below the main conversation | docs + live |
| Entry point | Skill `skills/nexus/SKILL.md` → `/nexus <request>` | docs + live |
| Natural-language activation | The skill's `description`; Claude decides whether to invoke it | live, **unreliable** (*v0.2.1*): in initialised projects Claude invoked the skill in every measured run; in uninitialised directories in 1 of 3 runs. A measurement, not a guarantee; `/nexus` is the reliable entry |
| Parallel execution | Several Agent tool calls in one message; each task in its own git worktree | docs |
| Who is calling (per agent) | Hook input inside a subagent carries `agent_id` (unique per invocation) and `agent_type`; both are absent in the main session | verified on 2.1.332, macOS |
| Pointing an agent at its workspace | `hookSpecificOutput.updatedInput` from a `PreToolUse` hook rewrites the tool input | verified on 2.1.332, macOS, for Bash, Read, Grep, Glob and Write |
| Restricting an agent that needs Bash | `PreToolUse` guard hooks in agent frontmatter → `agentnexus hook guard-bash\|guard-write\|guard-read` (exit 2 blocks) | docs + live |
| Guarding the main session during a workflow | `PreToolUse` hooks in **skill** frontmatter → `guard-bash session`, `guard-write` | verified on 2.1.332, macOS: they run in the main session and can block, also for a project-level skill in `claude -p` |
| Read-only review agents | `nexus-reviewer`, `nexus-security`, `nexus-researcher` are given **no** Bash/Write/Edit tools | docs + live |
| Runtime model verification | `claude -p --output-format json` → `modelUsage` keys (full model ids) | live |
| Unavailable-model detection | `is_error: true`, `api_error_status: 404`, empty `modelUsage` | live |
| Automatic model fallback | Claude Code's own `--fallback-model` / `fallbackModel` chain (applies to subagents too) | docs + live (main model) |
| Subagent metrics | Skill-scoped `PostToolUse` (matcher `Agent`) and `Stop` hooks in the `/nexus` frontmatter → `agentnexus hook post-agent` imports the session's finished `nexus-*` subagents, nested ones included | live |
| Session id | `$CLAUDE_CODE_SESSION_ID` in Bash; `session_id` in hook input | docs |
| Session recovery | Journalled task state under `~/.agentnexus/projects/<id>/` + `agentnexus task recover`; Claude Code's own `--continue` / `--resume` for the conversation | docs + live |
| Verifying who approved | The assistant message that issued `agentnexus task review … --reviewer orchestrator` in the session transcript carries the runtime `model`; the transcript's `meta.json` carries `agentType` | live |
| Detecting an API failure | `StopFailure` hook matchers (`rate_limit`, `model_not_found`, …); Agent tool result text "Agent terminated early due to an API error" | docs only — a real limit could not be provoked |
| Permission management | No `allowed-tools`, no settings changes. One exception made by a hook: orchestrator commands that consist only of allow-listed `agentnexus` calls get `permissionDecision: allow` (see below) | live |
| Context management | Each agent has its own context; durable state lives outside the conversation | docs |

## Mechanisms measured but not used

| Mechanism | Observed (verified on 2.1.332, macOS) | Why AgentNexus does not rely on it |
|---|---|---|
| `isolation: worktree` in an agent definition | Creates `<project>/.claude/worktrees/agent-<id>` from the committed HEAD | AgentNexus creates its own worktrees with git: one per **task** (`.agentnexus/worktrees/<task>`, branch `agentnexus/<task>`), started from the integration branch and reused across correction rounds |
| `PostToolUse` for Bash as a source of test results | The payload carries stdout/stderr but **no exit code**; a non-zero exit fires `PostToolUseFailure` with `error: "Exit code N…"` | Tests are executed by `agentnexus` itself, which records the exit code. Recording results from the harness is on the roadmap, not implemented |
| `permissionDecision: "ask"` together with `updatedInput` | In a `claude -p` run the call is blocked | Rewrites are returned **without** a permission decision, so the normal permission flow continues |

## What is not supported (and what AgentNexus does instead)

| Wanted | Reality in 2.1.332 | AgentNexus behaviour |
|---|---|---|
| Remaining quota / usage | Only status-line commands receive `rate_limits` (Pro/Max/Ultra, after the first response). No hook, CLI or JSON field exposes it. | Reported as **unknown**. Never estimated. |
| Automatic switch when Fable's **usage limit** is reached | `--fallback-model` explicitly does **not** trigger on rate-limit, auth or billing errors — only on overloaded/unavailable/non-retryable server errors. | Manual, deterministic procedure below. |
| Per-subagent fallback field in frontmatter | Not documented. | Session-level `--fallback-model` (your launch flag) or `agentnexus orchestrator use`. |
| Guaranteed natural-language activation | Skills are invoked by Claude's judgement, and the first use of a skill asks for permission (`Skill(nexus)`); in `-p` runs it must be allowed explicitly or it is denied and Claude does the work itself. | `/nexus` is the reliable entry; the description is written to make automatic activation likely. |
| Verified runtime model inside a normal interactive session | Only transcripts and `-p` JSON show it. | `/nexus`'s hook imports it from subagent transcripts; `agentnexus models check --live` probes it on demand. |
| Skill-scoped `SubagentStop` hook | Documented, and registered (debug log: *Added session hook for event SubagentStop*), but **never fired** in live tests on 2.1.332, with or without a matcher. A skill-scoped `PostToolUse` hook does fire. | `/nexus` uses `PostToolUse` on the `Agent` tool and imports finished subagents of the session (nested ones included). |
| Hooks for project-scope subagents in `-p` runs | Project subagent frontmatter hooks need workspace trust; `-p` sessions do not count. | Install in user scope (the default) or pass the agents with `--agents`. |
| Per-task file-system confinement | The Bash sandbox is session-level; it cannot be set per subagent or per task; not supported on native Windows. | Worktrees separate the *work*, the scope gate checks the *result*; neither confines an agent's shell. |

## Permission boundaries: what actually enforces what

Tested on 2.1.332 (macOS) with throw-away agents before relying on any of it:

| Mechanism | Result | Consequence for AgentNexus |
|---|---|---|
| Omitting a tool from `tools` | The agent does not have it. | **The only boundary that holds everywhere.** Reviewer, security and researcher get `Read, Grep, Glob` (+ web tools for the researcher); the orchestrator gets only `Agent, Bash`. |
| `tools: Read, Bash(git status *)` | **Not a restriction**: the agent ran `touch` successfully. (*v0.2.1*) | Bash patterns are never used as a boundary. |
| `permissionMode: plan` in a subagent | **Ignored** when the parent session is in `acceptEdits`/`auto`/`bypassPermissions` (documented and observed: the agent wrote files). (*v0.2.1*) | Not relied on. |
| `PreToolUse` hook in agent frontmatter, agent supplied by `--agents` | **Blocks** the call (exit 2); held even with a permissive parent. Input carries `agent_id`, `agent_type`, `session_id`, `cwd`, `tool_input`. | Used for the orchestrator's Bash allowlist, destructive-command denial, write-target and workspace enforcement, and agent claims. |
| Same hook in a **project-level** agent file under `claude -p` | **Does not run** (documented: project subagent hooks need the workspace trust dialog; `-p` does not count). | Guards are inactive in headless project-scope runs unless agents are passed with `--agents "$(agentnexus agents-json)"`. |
| Same hook in a **user-level** agent file (`~/.claude/agents`) | **Runs** — in `claude -p`, in an interactive session, and for nested subagents. | The intended deployment (one global install) has working guards. |
| `PreToolUse` hook in **skill** frontmatter | **Runs in the main session and can block**, also for a project-level skill in `claude -p`. | All workflow skills except the read-only `nexus-status` carry a narrow session guard. Skill hooks are dropped when a session is resumed. |
| `updatedInput` without a permission decision | The tool runs with the rewritten input and the **normal permission flow continues**. | Writer commands and reads are pointed at the task workspace without changing what you are asked to approve. |
| Hooks and the Bash sandbox | Hooks run **outside** the sandbox. | The guard hooks' own writes (guard trace, heartbeats, agent claims) do not depend on the sandbox profile; task changes made by an agent's `agentnexus` command from Bash do. |
| Bash sandbox | Session-level only; with `sandbox.enabled` and `allowUnsandboxedCommands: false` Bash cannot write outside the project. Not supported on native Windows. | AgentNexus never writes sandbox settings; recommended to the user as the real file-system boundary. |
| Agent identity inside Bash | No agent id/type/model variable exists; only `CLAUDE_CODE_SESSION_ID`. (*v0.2.1*) | Identity is taken from hook input and transcripts. The orchestrator guard passes it on by exporting `AGENTNEXUS_AGENT_ID` / `AGENTNEXUS_AGENT_TYPE` in front of the command; agents that set these variables themselves are refused. |

### What the guard hooks return to Claude Code

The rules are in `src/agentnexus/guards.py` and described in
[ARCHITECTURE.md](ARCHITECTURE.md#agent-permissions-and-guard-hooks). At the
hook boundary there are three outcomes:

| Hook | Blocks (exit 2 + message) | Rewrites (`updatedInput`) | Permission decision |
|---|---|---|---|
| `guard-bash orchestrator` | anything outside the allowlist; unparseable input (fail closed) | prefixes `export AGENTNEXUS_AGENT_ID=… AGENTNEXUS_AGENT_TYPE=…;` when the command calls `agentnexus` | `allow` **only** when every part of the command is an `agentnexus` call (or `echo` / `true`) that passed the allowlist; otherwise none |
| `guard-bash writer` | denylisted commands; user-only `agentnexus` commands; `AGENTNEXUS_*` identity variables; state, `.git` internals, `.claude/` writes; branch switching in a workspace; a second agent instance on a claimed task | `cd <workspace> && <command>` when the agent's task has a workspace | none — your permission settings apply unchanged |
| `guard-write` | targets outside the project, protected paths, paths outside the task's declared files, the main checkout when the task has a workspace (the message names the workspace path) | — | none |
| `guard-read` | **never** | `file_path` / `path` of Read, Grep, Glob mapped into the agent's task workspace | none |
| `guard-bash session` (skills) | user-approval commands, identity variables, direct state-file writes | — | none |

Consequences worth knowing:

- The orchestrator's pure `agentnexus` commands run **without a permission
  prompt**. They passed the allowlist first (own project only, orchestration
  subcommands only, no command after `--`, no `integrate --apply`, no `task
  approve`). A command that also contains `cat`, `git` or anything else is not
  auto-approved.
- Nothing a writing agent runs is auto-approved.
- The writer guard is a denylist and the `cd` rewrite only sets the starting
  directory: this is coordination, **not a sandbox** — `python -c …` can still
  write anywhere your account can.
- `agentnexus task verify` is the one `agentnexus` command that runs another
  program. When `quality_gates.test_command` is set it runs **only** that
  command. `/nexus` asks you to confirm the project's test command and pins it
  (`agentnexus config test-command -- <command>`); agents cannot pin or change
  it, and the orchestrator can never pass its own command.

Both Bash guards were re-tested live after an independent security review of
the first version found bypasses (a `#` comment trick, `verify -- sh -c …`, a
side project via `--project-dir`, `.AGENTNEXUS/…` spellings, `.git/hooks`):
all are blocked since v0.2.1.

### Where the guard hooks run (verified 2026-11-27, Claude Code 2.1.332, macOS)

| Installation | `claude -p` | Interactive session | Nested subagent (orchestrator → specialist) |
|---|---|---|---|
| User scope (`~/.claude/agents`) | **runs** (verified) | **runs** (verified) | **runs** (verified) |
| `--agents "$(agentnexus agents-json)"` | **runs** (verified) | not tested | **runs** (verified) |
| Project scope (`<project>/.claude/agents`) | **does not run** (verified) | documented to run after the trust dialog; not tested | not tested |

The session guard in skill frontmatter runs in the main session and can block,
also for a project-level skill in `claude -p` (verified on 2.1.332, macOS).
None of this has been verified on Linux or Windows.

AgentNexus cannot ask Claude Code whether hooks are enabled, so every guard
call leaves a trace for its session and agent type in `guard-state.json` in
the project's state directory. At completion the **enforcement gate** looks
for a trace of an **agent** guard made in the task's session since the task
was last started — the main-session skill guard alone does not count, because it says
nothing about the writing agents. Found → pass; not found → the result says so
(`[WARN]`), and for priorities in `quality_gates.enforce_guards_for` (default
`critical`) completion **fails** unless you approve the task yourself. Nothing
continues silently with guards off.

### Claude Code's Bash sandbox and AgentNexus state

**Worktrees cannot be created inside the sandbox** (verified on 2.1.332, macOS,
four probes and one full run): `git worktree add` fails with `could not create
directory of '.git/worktrees/<name>': Operation not permitted`, with the default
sandbox, with the printed profile, and with `.git/worktrees` listed in
`filesystem.allowWrite`. Commits, new directories elsewhere in `.git` and
ordinary files are allowed. AgentNexus therefore probes `.git/worktrees` when
a task begins; if it is not writable the task works in the project directory
(`workspace: {mode: shared, reason: …}`), exactly as in a project without git.

Measured with `claude -p --settings '<json>'` (session-only; no settings file
was touched), macOS:

| Attempt from the agent's Bash | Sandbox off | Sandbox on |
|---|---|---|
| write a file outside the project | succeeds | **blocked** (with `allowUnsandboxedCommands: false`) |
| write a path listed in `denyWrite` (`.claude/…`, `.git/hooks/*`) | succeeds | **blocked** (*v0.2.1*) |
| write another task's files inside the project | succeeds | succeeds (*v0.2.1*) |

In v0.2.1, when the state lived in `<project>/.agentnexus/`, no tested
configuration protected it from Bash while leaving the `agentnexus` command
usable by agents: `denyWrite` on `.agentnexus` also stopped the CLI
("Operation not permitted" on the lock file, even with `excludedCommands`).

What this means for v0.3.0:

- The sandbox confines Bash to the project (which includes the task worktrees
  under `.agentnexus/worktrees/`). It **cannot express per-task file scopes**:
  one task's shell can still write another task's workspace or the main
  checkout.
- Task state is now outside the project, so a sandboxed `agentnexus` command
  could not record anything unless that directory is allowed.
  `agentnexus sandbox-settings` therefore prints a profile with
  `sandbox.enabled`, `denyWrite` for `<project>/.claude`, `<project>/.git/hooks`
  and the approval-passphrase file, and `allowWrite` for this project's state
  directory. Use it as `claude --settings "$(agentnexus sandbox-settings)"`;
  AgentNexus never writes it into your settings. The printed profile does not
  set `allowUnsandboxedCommands`; that choice is yours.
- That `allowWrite` keeps the state writable for agents too. A state store
  that sandboxed agents cannot write — changes executed by the hook process,
  which runs outside the sandbox — is designed
  (`docs/plans/V0.3.0_ARCHITECTURE.md` §7.3) but **not implemented**.
- Alternatively keep the state inside the project (`agentnexus state location
  project`, your own terminal); `agentnexus doctor` reports when the state
  directory is not writable.

## Critical approvals: configured vs. verified model

A critical task (`approval_priorities`, default `critical`) needs a final
approval. Each approval record in the task state contains:

| Field | Meaning |
|---|---|
| `task_id`, `id`, `at` | which task, which evidence entry, when |
| `reviewer` | approval identity: `orchestrator` or `user` |
| `configured_model` | the orchestrator model in the installed agent file at that moment — **a setting, not proof** |
| `session` | Claude Code session id the command ran in |
| `verified_runtime_model` | the `model` of the assistant message that issued the approval command, read from the session transcript; `null` until verified |
| `issuer_agent_type` | `nexus-orchestrator`, `main-session`, or whichever agent actually issued it |
| `verification_source`, `verified_at` | `claude-code-transcript` / `interactive-tty` / `passphrase`, and when |
| `fingerprint` | the content the approval was given for (the git tree of the task commit in a workspace) |

Verification binds each record to exactly one command of one tool call: the command must
start with `agentnexus`, name the task as its positional argument, have been
issued in this project shortly before the record, and not already have been
used to verify another record — so one genuine approval cannot be "replayed"
to validate a later one, and an `echo`-ed or summarised command is not an
approval. The matched command's id is stored as `issuer_tool_use_id`.

The gate passes only if the runtime model was verified, belongs to the Fable or
Opus family, and the issuer was the orchestrator (or the main session). An
approval that cannot be verified — no session id, transcripts not persisted,
another machine — **fails** with an explicit message; it is never shown as
verified. `quality_gates.require_verified_approval: false` is an explicit
opt-out and the gate result then says "runtime model NOT verified".

**Your own approval** is the safe alternative: run `agentnexus task approve
<ID>` in a normal terminal. It shows the task, its evidence and gate status,
and records the approval only after you type the task id (and only if the
task did not change while you were reading). It refuses to run without a TTY,
inside a Claude Code session, or when Claude Code is an ancestor process, and
the guard hooks — agent and session guards alike — deny it.
(`agentnexus task review --reviewer user` is rejected.)

**Approval passphrase (recommended).** Detecting "a terminal outside Claude
Code" shows presence at a terminal; it is not authentication, and a process
that detaches from Claude Code and drives a pseudo-terminal can imitate it.
`agentnexus approval set-passphrase` adds a knowledge factor: only a salted
PBKDF2 hash is stored (`~/.agentnexus/approval.json`, mode 600); `task approve`
then asks for the passphrase and records `verification_source: passphrase`.
An approval without it is labelled "interactive terminal only — presence at a
terminal, not authentication", and `quality_gates.require_approval_passphrase`
makes the passphrase mandatory for a project.

**The actual trust boundary.** These mechanisms stop silent, accidental and
replayed approvals and an agent that stays within its tools. They do not stop
a process that runs with your user's file permissions and an unrestricted
shell: it can edit the task state, forge transcript files, or — when the
sandbox is off — replace the passphrase hash. The sandbox profile protects the
passphrase file and everything else outside the project, but it has to leave
the state directory writable. None of this is cryptographic proof of who
approved.

**Binding unit.** A verified record is bound to one `agentnexus task review`
*command*, identified as `<transcript file>:<tool call id>#<position in the
command line>`. A Bash call that chains several review commands therefore
verifies several records — one each — and no command can verify a second
record. (Until v0.3.0 the unit was the whole tool call, which left the
orchestrator's approval unverified whenever it was chained after other
verdicts.)

## Claude desktop app

Verified with one real project built from the desktop app on macOS
(2026-11-27; orchestrator on `claude-fable-5-1`, eleven tasks, global
installation). What differs from the terminal client, and how AgentNexus
handles it:

| Desktop behaviour (observed) | Handling |
|---|---|
| The `Agent` tool starts the orchestrator as a **background** agent (`requestShape: background`) and returns at once, whatever the skill asks for | Skills invoke the orchestrator once and wait for its completion notification; they never start a second one. `task begin` refuses a task an agent already holds in the current round; `agentnexus brief` shows progress and who holds what. Subagent transcripts have the same structure as in the terminal client, so metrics import and approval verification work unchanged |
| The orchestrator ran on `claude-fable-5-1` | Any `claude-fable-*` runtime model read from the transcript counts as Fable; a name that merely resembles it does not |
| The orchestrator chained several `task review` commands in one Bash call | Each command in the call verifies its own record (see *Critical approvals*) |
| The working directory was a scratch workspace under `…/Claude/scratch-workspaces/…` | Reported as `temporary_workspace` by `detect` and `brief`; `init` refuses there without `--allow-temporary`; `/nexus` asks the user where the project should live. Nothing is moved or deleted |
| The built-in terminal panel and `!` commands run inside Claude | `task approve` and `approval set-passphrase` refuse to run there by design; the printed instruction names a terminal application outside Claude and the full command with `--project-dir` |

Not verified in the desktop app: Windows and Linux builds; what happens to a
scratch workspace when its conversation is deleted.

## Model hierarchy

| Tier | Model (balanced) | Agents |
|---|---|---|
| Supreme orchestrator | Fable 5.2 (`fable`) | `nexus-orchestrator` |
| Technical lead | Opus 5.5 (`opus`) | `nexus-architect`, `nexus-security`, `nexus-debugger` |
| Execution | Sonnet 5.5 (`sonnet`) | `nexus-developer`, `nexus-reviewer`, `nexus-database` |
| Routine | Haiku 5.5 (`haiku`) | `nexus-documentation` (docs, memory notes), `nexus-researcher` (routine research, code location) |

Profiles: `economy` (no Fable or Opus; orchestrator on Sonnet), `balanced`
(above), `maximum` (Fable orchestrator, Opus everywhere else except
documentation on Sonnet), `custom` (balanced plus your `--model ROLE=MODEL`
overrides; at least one is required). Model ids used in this project come from
the installed CLI and live probes: `claude-fable-5-2`, `claude-opus-5-5`,
`claude-sonnet-5-5`, `claude-haiku-5-5`.

### Keeping Fable for decisions

Fable's usage is limited and every orchestrator turn re-reads its whole
context, so the orchestrator is built to take few turns and carry little:

- it has **two tools**, `Agent` and `Bash` — no Read/Grep/Glob and no
  Write/Edit; facts about the code come from `nexus-researcher` (Haiku);
- its reasoning effort is pinned to **`medium`** in the agent definition,
  whatever the session's effort is;
- the lifecycle is **batched**: one Bash call plans and starts a batch
  (`agentnexus task add …; agentnexus task begin`), one finishes it
  (`agentnexus task finish <ID>…` — commit, tests, gates, integration,
  completion);
- delegation prompts are **one line** — `Task <ID>. Read <packet path> first
  and follow it.` — because `task begin` writes a task packet
  (`.agentnexus/packets/<ID>.md`) with everything the specialist needs;
  reviewers get a review packet the same way;
- `/nexus` runs in your main session, does the cheap detection and passes the
  `agentnexus brief` snapshot in, so the orchestrator does not have to look
  the state up;
- progress notes are written by the CLI, and durable state lives outside the
  conversation, so a re-invocation does not need to rebuild context.

The tool list, the effort and the batched commands are fixed in code; how well
the model follows the procedure is still prompt-dependent. The CLI cannot
measure how much of Fable's allowance a decision uses.

## Fallback and recovery procedure

**Model unavailable or overloaded** — handled by Claude Code if you launch with
a fallback chain (AgentNexus never writes this into your settings):

```bash
claude --fallback-model opus,sonnet
```

The chain applies to the main session and to subagents; the main model is
retried at the start of each turn.

**Fable usage limit reached** (no automatic switch exists):

1. Recognise it. `/nexus` reports that the orchestrator could not run;
   `agentnexus orchestrator status` lists failures recorded by the hooks
   (`rate_limit`, API error) and says what to do. It never shows a remaining
   quota figure.
2. Reach a safe task boundary: let the running agent finish, or return
   interrupted tasks to `pending` with `agentnexus task recover --apply`.
   `agentnexus task list` shows active tasks.
3. `agentnexus orchestrator fallback --reason "fable limit"` — moves one step
   down the chain Fable → Opus → Sonnet. It refuses while tasks are active
   (`--force` only if you are sure), rewrites only
   `agents/nexus-orchestrator.md` (model and mode banner), never a file you
   edited. `--live-check` probes the target model first. (`orchestrator use
   <model>` selects a specific model.)
4. Continue with `/nexus` or `/nexus-continue`. Nothing is lost: tasks and
   evidence are in the journalled task state, committed work is on the task
   and integration branches, memory is in `.agentnexus/memory/`; completed
   tasks cannot be started again, and the new orchestrator resumes from
   `agentnexus brief`.
5. On Sonnet the orchestrator is **restricted**: it coordinates routine work,
   but its approvals of critical tasks are rejected (the verified runtime model
   is not Fable/Opus). Those tasks wait in `reviewing` until you approve them
   (`agentnexus task approve <ID>`) or Fable/Opus returns.
6. When Fable is available again (`agentnexus models check --live --model
   fable` uses a little quota to find out): `agentnexus orchestrator restore`
   at the next safe task boundary. `orchestrator status` lists critical
   approvals that were given by a fallback model so they can be re-examined.

## Universal entry point

Install once for your user:

```bash
agentnexus install            # → ~/.claude (or $CLAUDE_CONFIG_DIR)
```

Then in any directory: `claude`, and `/nexus <what you want>` — or just
describe the work and let Claude pick the skill.

`/nexus` runs `agentnexus detect` and branches:

| Detected | Behaviour |
|---|---|
| `initialized` | continue with the steps below |
| `empty`, `new` | ask once for permission (unless the request already asks to set up here), `agentnexus init --git` — project memory plus a git repository, so each task can get its own workspace |
| `existing` | ask permission, `agentnexus init`, then `nexus-documentation` writes `architecture.md` (stack, layout, test commands, conventions) **before any change**, without touching project files |
| home directory / filesystem root | refuse |

Then, in every case: confirm and pin the test command if none is pinned
(`agentnexus config test-command -- <command>`), take the snapshot
(`agentnexus brief`), and hand the request, the project root and the brief to
`nexus-orchestrator`. If the brief reports the shared project directory because
of uncommitted changes, `/nexus` tells you that your changes stay untouched and
that tasks touching those files will not be isolated.

Afterwards `/nexus` relays the report. Verified work is on the branch
`agentnexus/integration` first; if commits are waiting it asks whether to apply
them (`agentnexus integrate --apply`, fast-forward only). The orchestrator
cannot apply them itself. `agentnexus config set integration.apply auto` makes
this automatic.

Project memory is per project root (`.agentnexus/`), task state per project
under `~/.agentnexus/projects/<id>/`. The root is found by walking up to the
nearest initialised directory (never into your home directory; a path inside a
task worktree resolves to the main project), else the git root, else the
current directory. Subagent metrics are only imported when the transcript's
working directory lies inside that root, so one project's data never lands in
another's. Existing `CLAUDE.md`, `.claude/agents`, `.claude/skills` and
settings are reported by `detect` and never modified.

## Live integration tests

`tests/live/` runs the real CLI (opt-in, uses your usage allowance):

```bash
AGENTNEXUS_LIVE=1 pytest tests/live -v
# with a total spend cap and an evidence report:
AGENTNEXUS_LIVE=1 AGENTNEXUS_LIVE_BUDGET=40 AGENTNEXUS_LIVE_REPORT=live-report.json pytest tests/live -v
```

`test_live_claude.py` covers models, fallback, `/nexus`, natural-language
activation and recovery. `test_live_scenarios.py` covers permission boundaries
with real agents, self-healing (success and exhausted budget), parallel and
conflicting tasks, and six project scenarios; it passes the agent definitions
with `--agents` so guard hooks are active.

Each test installs AgentNexus in project scope inside a temporary directory,
caps spend with `--max-budget-usd`, and fails if the fingerprint of your global
configuration (`settings*.json`, `CLAUDE.md`, `agents/`, `skills/`,
`commands/`) changes.

Results are recorded in `CHANGELOG.md` and `AGENTNEXUS_TECHNICAL_HANDOVER.md`.
Most scenarios ran once, on macOS; prompt-dependent behaviour needs repeated
runs before it can be called reliable (see [ROADMAP.md](../ROADMAP.md),
"Before a public release").
