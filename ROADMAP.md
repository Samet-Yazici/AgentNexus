# Roadmap

Items move to a release only when they are implemented and tested. Nothing on
this list is available today unless it is marked done.

**Scope rule:** AgentNexus is an orchestration layer for Claude Code. Other
providers are not on this roadmap.

## Done

- **v0.1.0** — installer, agents, skills, project memory, model profiles,
  safe install/uninstall.
- **v0.2.0 — Intelligence layer, Claude Code native** — deterministic task
  runtime (graph, states, file-conflict prevention, quality gates with executed
  evidence, bounded self-healing, session recovery); Fable orchestrator with an
  Opus/Sonnet/Haiku hierarchy; universal `/nexus` entry point; orchestrator
  fallback at safe task boundaries; scope-aware `status` / `doctor`;
  transcript-based metrics; opt-in live tests.
- **v0.2.1 — Stability and security** — verified approvals, evidence bound to
  code, tool-restricted review agents and guard hooks, session ownership,
  resumable installs, two independent reviews with all confirmed critical/high
  findings fixed.
- **v0.3.0 — Isolation, ownership, performance, platforms**
  - one git worktree and branch per task; integration branch with squash
    merges, re-verification of the merged result and fast-forward-only apply
    to the user's branch; uncommitted user changes are never overwritten;
  - task state outside the project as snapshot + checksummed append-only
    journal, with crash recovery, backup, export and migration from v0.2.x;
  - per-agent task ownership from Claude Code's hook input (one writer per
    task and round);
  - evidence bound to the task commit; scope gate on the actual diff;
    red → green rule for bug fixes; mandatory review when existing tests
    change;
  - batched lifecycle (`task begin` / `task finish`, `brief`), task packets,
    a shorter orchestrator prompt with two tools and a pinned effort, a light
    hook entry path;
  - guard hooks for main-session skills; reads and shell commands of writing
    agents pointed at their workspace;
  - CI matrix executed and green on Windows (x64, ARM64), macOS (Intel, Apple
    Silicon), Ubuntu (x64, ARM64), Debian and Fedora, Python 3.10–3.13.

## Before a public release

1. **Live pass rates.** The live scenarios pass, but most ran once. Prompt-
   dependent behaviour needs repeated runs before it can be called reliable.
2. **Claude Code on Linux and Windows.** CI exercises the CLI, git and file
   handling on every platform, but the hooks and agents have run inside Claude
   Code on macOS only. Hook execution on Windows (which shell runs them,
   whether rewritten commands behave the same) is unverified.
3. **Publishing**: PyPI packaging decision, public repository, issue templates
   and a security contact.

## Next

- **Protected task state under Claude Code's sandbox.** Today a sandboxed
  session must be allowed to write the state directory, which keeps it writable
  for agents. Design: state changes executed by the hook process (outside the
  sandbox) with the caller identity taken from the hook input, test results
  recorded from the harness payload (`docs/plans/V0.3.0_ARCHITECTURE.md`
  §7.3). Needs verification on Linux/WSL2 and is not available on native
  Windows.
- **Review verdicts recorded from the harness** instead of being typed by the
  orchestrator (same design document, §9.2).
- **Approval strength recorded with the approval** (approvals are already
  bound to the content they were given for); an in-session approval channel if
  Claude Code delivers the user's answer to a hook.
- **Repeated live runs as the acceptance signal** for prompt changes: pass
  rates per scenario, token and turn budgets per scenario as regression limits.
- **Workspace conveniences**: a pinned setup command per workspace, smarter
  linking of dependency directories, support for repositories with submodules
  or Git LFS.
- **Secret handling**: allow-listed environment for test runs, secret scan of
  review packets.
- **Usage-limit awareness** if Claude Code exposes remaining quota through a
  supported interface. Until then quota stays "unknown".

## Later

- Per-task token budgets — only if a supported interface exposes usage during
  execution.
- A read-only HTML/TUI view of the task graph, workspaces and metrics.

## Will not do

- Estimated token or quota numbers, or claims about the runtime model that were
  not read from Claude Code output.
- Editing global Claude Code configuration, permission or sandbox settings on
  the user's behalf.
- Automatic model switching that Claude Code does not support.
- Describing worktrees or guard hooks as a security sandbox.
- Reducing the agent team without measurements showing that quality is
  preserved.
