# AgentNexus on Claude Code

Claude Code is AgentNexus' primary — and currently only — provider. Everything
below was checked against **Claude Code 2.1.332**: by reading the official
documentation (code.claude.com/docs) and, where marked *live*, by running the
real CLI on an authenticated account.

## Native mechanisms used

| Need | Mechanism AgentNexus uses | Verified |
|---|---|---|
| Specialist agents | Subagent files `agents/nexus-*.md` with `name`, `description`, `tools`, `model` frontmatter | docs + live |
| Model per agent | `model:` = `fable`, `opus`, `sonnet`, `haiku`, `inherit` or a full id | docs; all four aliases live |
| Orchestrator delegating to specialists | Nested subagents: `nexus-orchestrator` has the `Agent` tool; nesting is allowed up to three layers below the main conversation | docs + live |
| Entry point | Skill `skills/nexus/SKILL.md` → `/nexus <request>` | docs + live |
| Natural-language activation | The skill's `description`; Claude decides whether to invoke it | live, **unreliable**: in initialised projects (`.agentnexus/` present) Claude invoked the skill in every measured run; in uninitialised directories it did so in 1 of 3 runs ("start a new project" yes; small library and "tests fail, fix them" no — Claude did the work itself). A measurement, not a guarantee; `/nexus` is the reliable entry |
| Parallel execution | Several Agent tool calls in one message | docs |
| Runtime model verification | `claude -p --output-format json` → `modelUsage` keys (full model ids) | live |
| Unavailable-model detection | `is_error: true`, `api_error_status: 404`, empty `modelUsage` | live |
| Automatic model fallback | Claude Code's own `--fallback-model` / `fallbackModel` chain (applies to subagents too) | docs + live (main model) |
| Subagent metrics | Skill-scoped `PostToolUse` (matcher `Agent`) and `Stop` hooks in the `/nexus` frontmatter → `agentnexus hook post-agent` imports the session's finished `nexus-*` subagents, nested ones included | live |
| Session id | `$CLAUDE_CODE_SESSION_ID` in Bash; `${CLAUDE_SESSION_ID}` in skills | docs |
| Session recovery | Persistent `.agentnexus/tasks.json` + `agentnexus task recover`; Claude Code's own `--continue` / `--resume` for the conversation | docs + live |
| Read-only review agents | `nexus-reviewer`, `nexus-security`, `nexus-researcher` are given **no** Bash/Write/Edit tools | docs + live |
| Restricting an agent that needs Bash | `PreToolUse` guard hooks in agent frontmatter → `agentnexus hook guard-bash|guard-write` (exit 2 blocks) | docs + live (via `--agents`) |
| Verifying who approved | The assistant message that issued `agentnexus task review … --reviewer orchestrator` in the session transcript carries the runtime `model`; the transcript's `meta.json` carries `agentType` | live |
| Detecting an API failure | `StopFailure` hook matchers (`rate_limit`, `model_not_found`, …); Agent tool result text "Agent terminated early due to an API error" | docs only — a real limit could not be provoked |
| Permission management | Nothing pre-approved: no `allowed-tools`, no settings changes | — |
| Context management | Each agent has its own context; durable state lives in `.agentnexus/` | docs |

## What is not supported (and what AgentNexus does instead)

| Wanted | Reality in 2.1.332 | AgentNexus behaviour |
|---|---|---|
| Remaining quota / usage | Only status-line commands receive `rate_limits` (Pro/Max/Ultra, after the first response). No hook, CLI or JSON field exposes it. | Reported as **unknown**. Never estimated. |
| Automatic switch when Fable's **usage limit** is reached | `--fallback-model` explicitly does **not** trigger on rate-limit, auth or billing errors — only on overloaded/unavailable/non-retryable server errors. | Manual, deterministic procedure below. |
| Per-subagent fallback field in frontmatter | Not documented. | Session-level `--fallback-model` (your launch flag) or `agentnexus orchestrator use`. |
| Guaranteed natural-language activation | Skills are invoked by Claude's judgement, and the first use of a skill asks for permission (`Skill(nexus)`); in `-p` runs it must be allowed explicitly or it is denied and Claude does the work itself. | `/nexus` is the reliable entry; the description is written to make automatic activation likely. |
| Verified runtime model inside a normal interactive session | Only transcripts and `-p` JSON show it. | `/nexus`'s hook imports it from subagent transcripts; `agentnexus models check --live` probes it on demand. |
| Skill-scoped `SubagentStop` hook | Documented, and registered (debug log: *Added session hook for event SubagentStop*), but **never fired** in live tests on 2.1.332, with or without a matcher. A skill-scoped `PostToolUse` hook does fire. | `/nexus` uses `PostToolUse` on the `Agent` tool and imports finished subagents of the session (nested ones included). |
| Hooks for project-scope subagents in `-p` runs | Project subagent frontmatter hooks need workspace trust; `-p` sessions do not count. | AgentNexus puts its hook on the skill, not on agents; metrics are optional either way. |

## Permission boundaries: what actually enforces what

Tested on 2.1.332 with throw-away agents before relying on any of it:

| Mechanism | Result | Consequence for AgentNexus |
|---|---|---|
| Omitting a tool from `tools` | The agent does not have it. | **The only boundary that holds everywhere.** Reviewer, security and researcher get `Read, Grep, Glob` (+ web tools for the researcher). |
| `tools: Read, Bash(git status *)` | **Not a restriction**: the agent ran `touch` successfully. | Bash patterns are never used as a boundary. |
| `permissionMode: plan` in a subagent | **Ignored** when the parent session is in `acceptEdits`/`auto`/`bypassPermissions` (documented and observed: the agent wrote files). | Not relied on. |
| `PreToolUse` hook in agent frontmatter, agent supplied by `--agents` | **Blocks** the call (exit 2); held even with a permissive parent. Input carries `agent_type`, `cwd`, `tool_input`. | Used for the orchestrator's Bash allowlist, destructive-command denial and write-scope enforcement. |
| Same hook in a **project-level** agent file under `claude -p` | **Does not run** (documented: project subagent hooks need the workspace trust dialog; `-p` does not count). | Guards are inactive in headless project-scope runs unless agents are passed with `--agents "$(agentnexus agents-json)"`. |
| Same hook in a **user-level** agent file (`~/.claude/agents`) | **Runs** — verified with the real global installation in `claude -p`, in an interactive session, and for nested subagents (depth 2). | The intended deployment (one global install) has working guards. |
| Bash sandbox | Session-level only; cannot be set per subagent; not supported on native Windows. | AgentNexus never writes sandbox settings; recommended to the user as the real file-system boundary. |
| Agent identity inside Bash | No agent id/type/model variable exists; only `CLAUDE_CODE_SESSION_ID`. | Identity is taken from hook input and transcripts, never from the environment. |

What the guards do (`src/agentnexus/guards.py`):

- **Orchestrator Bash — allowlist.** Orchestration subcommands of
  `agentnexus` for its own project only (`task …` except `approve`, `memory
  append`, `status`, `doctor`, `detect`, `metrics summary`, `orchestrator
  status`, `models check` without `--live`), never with a command after `--`;
  read-only git (`status`, `diff`, `log`, `show`, `rev-parse`, `ls-files`,
  `blame`, `describe`, `branch --show-current`; no `--ext-diff`/`--textconv`);
  `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `which`, `echo`, `pwd`, `date`,
  `stat`. No `cd`, no redirection to files, no command substitution, no
  subshells, no `$'…'` quoting, no environment assignments. Shell comments are
  not honoured (bash and the parser disagree on `#`). Unparseable input is
  blocked (fail closed).
- **Writing agents' Bash — denylist.** Publishing, history rewriting,
  discarding work, deleting outside the task, `sudo`, download-to-shell, and any
  write to `.agentnexus` state files or `.claude/` configuration. This is
  defence in depth, **not a sandbox**: `python -c …` can still do anything.
- **Write/Edit targets.** Must be inside the project; never `.agentnexus/`
  state (`tasks.json`, `config.json`, `metrics.jsonl`, locks, review packets,
  the generated board), `.claude/**` or `.git/**` — compared case- and
  Unicode-insensitively, and enforced even when the session's working
  directory is above the project; `CLAUDE.md` only when a task lists it
  explicitly; and — while tasks are running — inside the declared file scopes
  of the running tasks of that session.

`agentnexus task verify` is the one `agentnexus` command that runs another
program. When `quality_gates.test_command` is set it runs **only** that
command. `/nexus` asks you to confirm the project's test command and pins it
(`agentnexus config test-command -- <command>`); agents cannot pin or change
it, and the orchestrator can never pass its own command.

Both guards were re-tested live after an independent security review found
bypasses in the first version (a `#` comment trick, `verify -- sh -c …`, a
side project via `--project-dir`, `.AGENTNEXUS/…` spellings, `.git/hooks`):
all are blocked in v0.2.1.

### Where the guard hooks run (verified 2026-11-27, Claude Code 2.1.332)

| Installation | `claude -p` | Interactive session | Nested subagent (orchestrator → specialist) |
|---|---|---|---|
| User scope (`~/.claude/agents`) | **runs** (verified) | **runs** (verified, transcript `entrypoint: cli`) | **runs** (verified: `bash-orchestrator:nexus-orchestrator`, `write:nexus-developer` recorded in one session) |
| `--agents "$(agentnexus agents-json)"` | **runs** (verified) | not tested | **runs** (verified) |
| Project scope (`<project>/.claude/agents`) | **does not run** (verified) | documented to run after the trust dialog; not tested | not tested |

AgentNexus cannot ask Claude Code whether hooks are enabled, so every guard
call leaves a trace for its session in `.agentnexus/guard-state.json`. At
`task complete` the **enforcement gate** looks for a trace made in the task's
session since the task started: found → pass; not found → the result says so
(`[WARN]`), and for priorities in `quality_gates.enforce_guards_for` (default
`critical`) completion **fails** unless you approve the task yourself. Nothing
continues silently with guards off.

### Claude Code's Bash sandbox: what it can and cannot do (tested)

Tested with `claude -p --settings '<json>'` (session-only; no settings file was
touched), macOS, a project outside the temp directory:

| Attempt from the agent's Bash | Sandbox off | Sandbox on (`agentnexus sandbox-settings`) | Sandbox on + `denyWrite` on `.agentnexus` |
|---|---|---|---|
| write a file outside the project | succeeds | **blocked** | blocked |
| write `.claude/settings.json`, `.git/hooks/*` (listed in `denyWrite`) | succeeds | **blocked** | blocked |
| write another task's files inside the project | succeeds | succeeds | succeeds |
| overwrite `.agentnexus/tasks.json` | succeeds | succeeds | **blocked** |
| `agentnexus task add …` | works | works | **fails** ("Operation not permitted" on the lock file, even with `excludedCommands: ["agentnexus"]`) |

Conclusions: the sandbox is session-level. It confines Bash to the project
(plus the temp directory) and honours `denyWrite`, but it **cannot express
per-task file scopes**, and no tested configuration protects `.agentnexus`
state from Bash while leaving the `agentnexus` command usable by agents.
`agentnexus sandbox-settings` therefore prints a profile for project
confinement and protection of `.claude/`, `.git/hooks`, `.git/config` and the
approval-passphrase directory — use it as `claude --settings "$(agentnexus
sandbox-settings)"`. AgentNexus never writes it into your settings. The
Write/Edit guard is **not** file-system isolation: Bash inside the project is
limited only by the denylist.

## Critical approvals: configured vs. verified model

A critical task (`approval_priorities`, default `critical`) needs a final
approval. Each approval record in `tasks.json` contains:

| Field | Meaning |
|---|---|
| `task_id`, `id`, `at` | which task, which evidence entry, when |
| `reviewer` | approval identity: `orchestrator` or `user` |
| `configured_model` | the orchestrator model in the installed agent file at that moment — **a setting, not proof** |
| `session` | Claude Code session id the command ran in |
| `verified_runtime_model` | the `model` of the assistant message that issued the approval command, read from the session transcript; `null` until verified |
| `issuer_agent_type` | `nexus-orchestrator`, `main-session`, or whichever agent actually issued it |
| `verification_source`, `verified_at` | `claude-code-transcript` / `interactive-tty`, and when |

Verification binds each record to exactly one tool call: the command must
start with `agentnexus`, name the task as its positional argument, have been
issued in this project shortly before the record, and not already have been
used to verify another record — so one genuine approval cannot be "replayed"
to validate a later one, and an `echo`-ed or summarised command is not an
approval. The matched call id is stored as `issuer_tool_use_id`.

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
the guard hooks deny it to agents. (`agentnexus task review --reviewer user` is
rejected.)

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
shell: it can edit `.agentnexus/tasks.json`, forge transcript files, or — when
the sandbox is off — replace the passphrase hash. Confining Bash with the
sandbox protects the passphrase file and everything outside the project, but
not `tasks.json`. None of this is cryptographic proof of who approved.

## Model hierarchy

| Tier | Model (balanced) | Agents |
|---|---|---|
| Supreme orchestrator | Fable 5.2 (`fable`) | `nexus-orchestrator` |
| Technical lead | Opus 5.5 (`opus`) | `nexus-architect`, `nexus-security`, `nexus-debugger` |
| Execution | Sonnet 5.5 (`sonnet`) | `nexus-developer`, `nexus-reviewer`, `nexus-database` |
| Routine | Haiku 5.5 (`haiku`) | `nexus-documentation` (docs, memory upkeep, status), `nexus-researcher` (routine research, code location) |

Profiles: `economy` (no Fable or Opus; orchestrator on Sonnet), `balanced`
(above), `maximum` (Fable orchestrator, Opus everywhere else except
documentation on Sonnet), `custom` (balanced plus your `--model ROLE=MODEL`
overrides; at least one is required). Model ids used in this project come from
the installed CLI and live probes: `claude-fable-5-2`, `claude-opus-5-5`,
`claude-sonnet-5-5`, `claude-haiku-5-5`.

### Keeping Fable for decisions

Fable's usage is limited, so the orchestrator is built to spend it only on
decisions:

- it has **no Write/Edit tools**; implementation, docs and memory upkeep go to
  cheaper agents;
- its prompt tells it to delegate file exploration to `nexus-researcher`
  (Haiku) and ask for short structured answers;
- it plans the whole task graph in one pass and launches independent agents in
  one message (batching);
- `/nexus` itself runs in your main session and does only cheap detection
  before handing over;
- durable state lives in `.agentnexus/`, so a re-invocation does not need to
  rebuild context.

These are prompt instructions; the CLI cannot measure how much of Fable's
allowance a decision uses.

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
4. Continue with `/nexus` or `/nexus-continue`. Nothing is lost: tasks,
   evidence and memory live in `.agentnexus/`, completed tasks cannot be
   started again, and the new orchestrator resumes from `agentnexus task next`.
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
| `initialized` | resume (`task recover`), then hand over |
| `empty`, `new` | ask once for permission (unless the request already asks to set up here), `agentnexus init`, hand over |
| `existing` | ask permission, `init`, read-only scan by `nexus-researcher` into `architecture.md` **before any change**, hand over |
| home directory / filesystem root | refuse |

Project memory is per project root (`.agentnexus/`). The root is found by
walking up to the nearest initialised directory (never into your home
directory), else the git root, else the current directory. Subagent metrics
are only imported when the transcript's working directory lies inside that
root, so one project's data never lands in another's memory. Existing
`CLAUDE.md`, `.claude/agents`, `.claude/skills` and settings are reported by
`detect` and never modified.

## Live integration tests

`tests/live/` runs the real CLI (opt-in, uses your usage allowance):

```bash
AGENTNEXUS_LIVE=1 pytest tests/live -v
# with a total spend cap and an evidence report:
AGENTNEXUS_LIVE=1 AGENTNEXUS_LIVE_BUDGET=40 AGENTNEXUS_LIVE_REPORT=live-report.json pytest tests/live -v
```

Results of the v0.2.1 validation run are in `AGENTNEXUS_TECHNICAL_HANDOVER.md`
(section 9); not every live test could be executed within the account's usage
window.

`test_live_claude.py` covers models, fallback, `/nexus`, natural-language
activation and recovery. `test_live_scenarios.py` (v0.2.1) covers permission
boundaries with real agents, self-healing (success and exhausted budget),
parallel and conflicting tasks, and six project scenarios; it passes the agent
definitions with `--agents` so guard hooks are active.

Each test installs AgentNexus in project scope inside a temporary directory,
caps spend with `--max-budget-usd`, and fails if the fingerprint of your global
configuration (`settings*.json`, `CLAUDE.md`, `agents/`, `skills/`,
`commands/`) changes. Results of the last run are recorded in `CHANGELOG.md`.
