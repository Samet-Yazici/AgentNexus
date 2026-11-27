# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.2.1   | Yes       |
| 0.2.0   | No (upgrade: unverified approvals and Bash-capable review agents) |
| 0.1.x   | No        |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's
private vulnerability reporting ("Security" tab → "Report a vulnerability") on
the project repository once it is published. Include affected version, steps
to reproduce and impact. We aim to acknowledge reports within 7 days.

## Security boundaries at a glance (v0.2.1)

Ordered from strongest to weakest. "Verified" means observed with Claude Code
2.1.332; see `docs/CLAUDE-CODE.md` for the experiments.

| Boundary | Enforced by | Strength | Known gap |
|---|---|---|---|
| Review agents cannot change anything | `nexus-reviewer`, `nexus-security`, `nexus-researcher` have no Bash/Write/Edit tools | Claude Code withholds the tool. Verified live. | None known inside Claude Code. |
| Installer never touches foreign files | Namespace check, manifest hashes, symlink refusal | Deterministic, tested | — |
| Task rules (states, dependencies, gates, limits) | `agentnexus` CLI | Deterministic for everything done **through the CLI** | A process with your file permissions can edit `.agentnexus/tasks.json` directly. |
| Evidence is about the current code | Round counter + content fingerprint of the task's files, checked at completion | Deterministic; independent of what agents report | Only the *declared* scope is fingerprinted; none is taken for a whole-project scope above 5,000 files / 200 MB. |
| Critical approval is genuine | Transcript verification bound 1:1 to the approving tool call (model, agent, project, time); interactive-only user approval with process-ancestry check | Prevents silent, accidental and replayed approvals | Transcript files and `tasks.json` can be forged by a local process with an unrestricted shell; a process that detaches from Claude Code and drives a pseudo-terminal can imitate the user. Not cryptographic. |
| Orchestrator does not do the work | No Write/Edit tools + Bash allowlist hook (own project only, orchestration subcommands only, no command after `--`) | Allowlist, fail closed. Verified live with `--agents`, including the bypasses found in review. | Hook must be running (see below). |
| Writers stay in their task's files | `guard-write` hook on Write/Edit; `.agentnexus` state, `.claude/`, `.git/` always protected | Enforced for the Write/Edit tools. Verified live with `--agents`. | **Bash is not confined to the scope.** No scope enforcement when no task is running. |
| A task belongs to one session | Session ownership checks in the CLI | Deterministic across sessions | Agents inside one Claude Code session share a session id and cannot be told apart. |
| Writers do not run destructive commands | `guard-bash writer` denylist | Catches known patterns only | A denylist: `python -c`, scripts and uncommon commands pass. **Not a sandbox.** |

**When do the guard hooks run?** Verified on Claude Code 2.1.332: for a
user-scope installation they run in `claude -p`, in interactive sessions and in
nested subagents; they run for agents passed with `--agents`; they do **not**
run for project-level agent files in `claude -p`. If `agentnexus` is not on
`PATH` the hook command fails and Claude Code continues.

**Guards off is never silent.** Each guard call leaves a per-session trace.
At completion the *enforcement* gate reports when no guard ran for the task's
session, and for critical tasks (`quality_gates.enforce_guards_for`) it fails
closed: the task completes only with your own approval.

**Bash is not isolated by AgentNexus.** The Write/Edit guard is not
file-system isolation: an agent's Bash can write anywhere in the project,
including `.agentnexus/tasks.json`. Claude Code's own sandbox (tested) confines
Bash to the project and protects paths you list, but cannot express per-task
scopes and cannot protect `.agentnexus` state without breaking the `agentnexus`
command. `agentnexus sandbox-settings` prints a recommended session profile;
AgentNexus never edits your settings, and the sandbox is not available on
native Windows.

**User approval is not authentication** unless you set an approval passphrase
(`agentnexus approval set-passphrase`); see docs/CLAUDE-CODE.md for the exact
trust boundary.

## Security design

AgentNexus writes files into your AI tool's configuration directory, so it is
built to be conservative:

- **Scope of writes.** Only `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` and
  `agentnexus/manifest.json` inside the target directory, plus files under
  `.agentnexus/` inside a project (`config.json`, `memory/`, `tasks.json`,
  `tasks.lock`, `metrics.jsonl`). The task store refuses symlinked paths.
- **No overwrites.** Existing files not created by AgentNexus are never
  modified. Files created by AgentNexus and later edited by the user are never
  overwritten or deleted.
- **Path containment.** Every path is checked to stay inside the target
  directory; absolute paths, `..` components and symlinks are refused. This
  also applies to paths read from the manifest, so a tampered manifest cannot
  delete arbitrary files.
- **Validated model values.** Model identifiers are validated against a strict
  pattern before being written into agent frontmatter.
- **No network, no telemetry.** AgentNexus never makes network requests and does
  not read credentials or environment secrets. `doctor` runs only
  `claude --version` with a timeout and without a shell.
  `status` and `doctor` never write anything.
- **Command execution.** `agentnexus task verify ID -- <command>` runs exactly
  the given command, as a list, without a shell, in the project directory, in
  its own process group with a timeout (the whole tree is killed on timeout).
  When `quality_gates.test_command` is set, it runs only that command and
  refuses any other — pin it. It stores the exit code, duration, parsed failing
  test ids and the last 20 lines of output in `tasks.json`. Common secret
  shapes (API keys, tokens, `password=`, bearer headers, private keys, URL
  credentials, JWTs) are masked in that stored tail; this is best effort, so
  avoid printing secrets in tests. The command line itself is stored unmasked. Skills do not declare `allowed-tools`, so every
  `agentnexus` invocation from Claude Code still goes through its permission
  prompt.
- **Transcript reading.** `agentnexus metrics import-session` reads Claude Code
  subagent transcripts for the session you name and stores only model names,
  token counts and timestamps — never message content. It is never run
  automatically.
- **Observation hooks.** The `/nexus` skill declares skill-scoped hooks —
  `PostToolUse` on the `Agent` tool and `Stop` running
  `agentnexus hook post-agent`, and `StopFailure` running
  `agentnexus hook stop-failure <category>` (records that an API failure
  category occurred; never a quota figure). Claude Code registers it
  only for the session in which `/nexus` is used; it is never written to a
  settings file. It reads the session's transcript path from the hook input,
  imports only *finished* `nexus-*` subagents in an initialised project whose
  root contains the transcripts' working directory, stores only model names,
  token counts and timestamps, and always exits 0 (it cannot block Claude
  Code).
- **Live model probes.** `agentnexus models check --live` and
  `agentnexus orchestrator use … --live-check` run `claude -p` with a fixed
  one-word prompt in an empty temporary directory, without session
  persistence. They use your account's usage and never run unless asked.
- **Project isolation.** Each project's memory lives in its own `.agentnexus/`.
  Project discovery never treats your home directory as a project root, and
  metrics from a session that worked in another directory are not imported.
- **No permission changes.** AgentNexus never edits Claude Code permission
  settings and never uses `--dangerously-skip-permissions`.
- **Prompt-injection posture.** Agent and skill instructions tell the model to
  treat repository files, web content and tool output as untrusted data.
  This reduces but cannot eliminate prompt-injection risk; review agent actions
  as you normally would.
