# Roadmap

Items move to a release only when they are implemented and tested. Nothing on
this list is available today unless it is marked done.

**Priority rule:** Claude Code is the primary provider. No work on other
providers starts until the Claude Code integration is stable and verified by
the live test suite.

## Done

- **v0.1.0** — installer, 8 agents, 9 skills, project memory, model profiles,
  safe install/uninstall.
- **v0.2.0 — Intelligence Layer, Claude Code native**
  - deterministic task runtime: graph, states, file-conflict prevention,
    quality gates with executed evidence, bounded self-healing, session
    recovery;
  - Fable 5.2 `nexus-orchestrator`, Opus/Sonnet/Haiku hierarchy, `custom`
    profile, orchestrator approval gate for critical tasks;
  - universal `/nexus` entry point with project detection and authorised
    initialisation; one global installation serves every project;
  - deterministic orchestrator fallback (`orchestrator use opus|sonnet|fable`)
    at safe task boundaries; quota reported as unknown;
  - scope-aware `status` / `doctor`; transcript-based metrics with project
    isolation; skill-scoped metrics hook;
  - live Claude Code integration tests (opt-in).
- **v0.2.1 — Stability and security** — verified approvals, evidence bound to
  code (rounds + fingerprints), tool-restricted review agents and guard hooks,
  session ownership, resumable installs, hardened metrics, cross-platform
  fixes and CI matrix (defined, not yet run), two independent reviews with all
  confirmed critical/high findings fixed.

## Release blockers (before any public release)

1. Run the CI matrix at least once (needs a push) and fix what Linux/Windows
   reveal; until then only macOS arm64 is verified.
2. Run the extended live scenarios and the real user-scope installation test
   (both need the owner's approval: account usage / global configuration).
3. Verify that guard hooks in **user-level** agent files run without a trust
   step (only `--agents` and project files have been tested).

## Next (v0.3.0 candidates)

- **Consolidate the agent team** to orchestrator, developer, reviewer,
  researcher and debugger, with architect and security optional and `database`
  folded into developer (see ARCHITECTURE.md → Agent team review). No QA agent.
- **Claim tokens per task** so agents inside one Claude Code session can be
  told apart (today they share the session id).
- **Confine writers' Bash to the task scope** — only possible with Claude
  Code's sandbox; document a recommended sandbox configuration and detect
  whether it is on.
- **Stronger user approval** — a channel an agent cannot drive (e.g. a
  one-time code shown only on the controlling terminal).
- **Weakened-test detection** in the tests gate (deleted tests, added skips)
  and a "failed before, passes after with the same command" rule for bug fixes.
- **Stabilise from live runs** — run `tests/live` repeatedly; tighten prompts
  where agent selection, scope declaration or evidence recording is
  inconsistent. Track pass rates per test, not single runs.
- **Usage-limit awareness without settings changes** — investigate whether a
  future Claude Code interface exposes `rate_limits` outside the status line.
  Until then quota stays "unknown". An *opt-in* status-line helper that writes
  the values to a local file could be offered, but only as an explicit user
  action that edits their own settings.
- **Scope enforcement after the fact** — compare `git diff` with the declared
  file scopes inside `task complete` (today the orchestrator checks it; the
  write guard covers only the Write/Edit tools).
- **Structured findings import** from reviewer/security agent output.
- Windows: verify hook execution under PowerShell and Git Bash, interactive
  approval under mintty, and file locking under WSL2/DrvFs.

## Later

- **Codex and Gemini CLI providers** — only after the above, and only once
  their agent/skill formats are verified against real installations. Until
  then they stay "planned" and selecting them is an error.
- Per-task token budgets — only if a supported interface exposes usage during
  execution.
- A read-only HTML/TUI view of the task graph and metrics.

## Will not do

- Fake provider adapters, estimated token or quota numbers, or claims about
  the runtime model that were not read from Claude Code output.
- Editing global Claude Code configuration, permission settings or hooks in
  settings files.
- Automatic model switching that Claude Code does not support.
