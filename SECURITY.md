# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | Yes       |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's
private vulnerability reporting ("Security" tab → "Report a vulnerability") on
the project repository once it is published. Include affected version, steps
to reproduce and impact. We aim to acknowledge reports within 7 days.

## Security design

AgentNexus writes files into your AI tool's configuration directory, so it is
built to be conservative:

- **Scope of writes.** Only `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` and
  `agentnexus/manifest.json` inside the target directory, plus
  `.agentnexus/` inside a project on `init`.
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
- **No permission changes.** AgentNexus never edits Claude Code permission
  settings and never uses `--dangerously-skip-permissions`.
- **Prompt-injection posture.** Agent and skill instructions tell the model to
  treat repository files, web content and tool output as untrusted data.
  This reduces but cannot eliminate prompt-injection risk; review agent actions
  as you normally would.
