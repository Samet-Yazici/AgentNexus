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
| Natural-language activation | The skill's `description`; Claude decides whether to invoke it | live: with the current description Claude invoked `Skill(nexus)` on its own in 3 of 3 runs and completed the work end to end once permitted; with an earlier, weaker description 0 of 1. A measurement, not a guarantee |
| Parallel execution | Several Agent tool calls in one message | docs |
| Runtime model verification | `claude -p --output-format json` → `modelUsage` keys (full model ids) | live |
| Unavailable-model detection | `is_error: true`, `api_error_status: 404`, empty `modelUsage` | live |
| Automatic model fallback | Claude Code's own `--fallback-model` / `fallbackModel` chain (applies to subagents too) | docs + live (main model) |
| Subagent metrics | Skill-scoped `PostToolUse` (matcher `Agent`) and `Stop` hooks in the `/nexus` frontmatter → `agentnexus hook post-agent` imports the session's finished `nexus-*` subagents, nested ones included | live |
| Session id | `$CLAUDE_CODE_SESSION_ID` in Bash; `${CLAUDE_SESSION_ID}` in skills | docs |
| Session recovery | Persistent `.agentnexus/tasks.json` + `agentnexus task recover`; Claude Code's own `--continue` / `--resume` for the conversation | docs + live |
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

1. Let the current agent finish or stop at a task boundary. `agentnexus task
   list` shows active tasks.
2. `agentnexus orchestrator use opus --reason "fable limit"` — refuses while
   tasks are active (use `--force` only if you are sure), rewrites only
   `agents/nexus-orchestrator.md` (model and a *fallback* mode banner), never a
   file you edited. Add `--live-check` to probe Opus first.
3. Continue with `/nexus` or `/nexus-continue`. State is in `.agentnexus/`.
4. If Opus is also limited: `agentnexus orchestrator use sonnet`. The
   orchestrator enters **restricted** mode: it keeps coordinating routine work,
   but the CLI rejects its final approval of critical tasks; those wait in
   `reviewing` for Fable/Opus or for you (`agentnexus task review ID
   --reviewer user --verdict approve`).
5. When Fable is available again (check with `agentnexus models check --live
   --model fable`): `agentnexus orchestrator use fable` at the next safe task
   boundary. `agentnexus orchestrator status` shows the current state.

The approval stamp records the **configured** orchestrator model at the time
of approval; it is not a runtime verification.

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
```

Each test installs AgentNexus in project scope inside a temporary directory,
caps spend with `--max-budget-usd`, and fails if the fingerprint of your global
configuration (`settings*.json`, `CLAUDE.md`, `agents/`, `skills/`,
`commands/`) changes. Results of the last run are recorded in `CHANGELOG.md`.
