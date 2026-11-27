# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.2.x   | Yes       |
| 0.1.x   | No        |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's
private vulnerability reporting ("Security" tab → "Report a vulnerability") on
the project repository once it is published. Include affected version, steps
to reproduce and impact. We aim to acknowledge reports within 7 days.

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
  the given command, as a list, without a shell, in the project directory, with
  a timeout. It stores the exit code, duration, parsed failing test ids and the
  last 20 lines of output in `tasks.json`; if your tests print secrets, those
  lines may be stored. Skills do not declare `allowed-tools`, so every
  `agentnexus` invocation from Claude Code still goes through its permission
  prompt.
- **Transcript reading.** `agentnexus metrics import-session` reads Claude Code
  subagent transcripts for the session you name and stores only model names,
  token counts and timestamps — never message content. It is never run
  automatically.
- **Hooks.** The `/nexus` skill declares two skill-scoped hooks —
  `PostToolUse` on the `Agent` tool and `Stop` — both running
  `agentnexus hook post-agent`. Claude Code registers it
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
