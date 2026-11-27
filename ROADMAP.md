# Roadmap

Items move to a release only when they are implemented and tested. Nothing on
this list is available today unless it is marked done.

## Done

- **v0.1.0** — installer, 8 agents, 9 skills, project memory, model profiles,
  safe install/uninstall.
- **v0.2.0 — Intelligence Layer** — task runtime (graph, states, file-conflict
  prevention), quality gates with executed evidence, bounded self-healing,
  session recovery, scope-aware `status`/`doctor`, transcript-based metrics,
  `nexus-brain` orchestrator.

## Next (v0.3.0 candidates)

- **Live integration test of v0.2.0 in a sandbox project** — run `nexus-brain`
  end to end in Claude Code: parallel batch, a forced test failure with
  self-healing up to the limit, an interrupted session resumed with
  `nexus-continue`, and `metrics import-session`. Requires explicit approval
  for the sandbox project.
- **Optional hook integration (opt-in, project scope only):** a `SubagentStop`
  hook that calls `agentnexus metrics import-session` automatically and
  heartbeats active tasks. Must be explicitly enabled; never written to global
  configuration.
- **Scope enforcement after the fact:** compare `git diff` against the declared
  file scopes inside `task complete` (today the skill does this check).
- **Structured findings import** from reviewer/security agent output.
- `task verify` presets per project (stored test command) so skills do not have
  to rediscover it.

## Later

- **Codex and Gemini CLI providers** — only once their agent/skill formats are
  verified against real installations. Until then they stay "planned" and
  selecting them is an error.
- Per-task token budgets — only if a provider exposes verifiable usage during
  execution.
- A read-only HTML/TUI view of the task graph and metrics.

## Will not do

- Fake provider adapters, estimated token counts, or claims about the runtime
  model that cannot be verified.
- Editing global Claude Code configuration or permission settings.
