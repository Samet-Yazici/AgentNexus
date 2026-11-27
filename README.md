# AgentNexus

[Türkçe](README.tr.md)

AgentNexus is an open-source, cross-platform orchestration layer for AI coding
tools. It installs a team of **specialist agents**, a set of **workflow skills**
and a **per-project memory** so that every session starts from what the
previous one learned.

> **Status: v0.1.0 (alpha).** The only implemented provider is **Claude Code**.
> Codex and Gemini CLI are planned; selecting them today returns a clear
> "not implemented" error instead of doing nothing silently.

## What you get

**8 specialist agents** (installed as `nexus-<role>`):

| Agent | Purpose | Tools |
|-------|---------|-------|
| `nexus-architect` | design, trade-offs, task breakdown | Read, Grep, Glob, Write, Edit |
| `nexus-developer` | implement planned tasks with tests | + Bash |
| `nexus-debugger` | reproduce → root cause → minimal fix | + Bash |
| `nexus-reviewer` | correctness and quality review (read-only) | Read, Grep, Glob, Bash |
| `nexus-security` | security audit (read-only) | Read, Grep, Glob, Bash |
| `nexus-researcher` | evidence-based technical research | Read, Grep, Glob, WebSearch, WebFetch |
| `nexus-database` | schemas, migrations, queries | + Bash |
| `nexus-documentation` | docs that match the code | Read, Grep, Glob, Write, Edit |

**9 skills:** `nexus-init`, `nexus-scan`, `nexus-plan`, `nexus-dev`,
`nexus-fix`, `nexus-test`, `nexus-audit`, `nexus-continue`, `nexus-status`.

**Project memory** in `.agentnexus/memory/`: `architecture.md`,
`decisions.md`, `progress.md`, `tasks.md`, `test-results.md` — plain Markdown
you can review in diffs.

## Requirements

- Python 3.10+
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (only needed to
  *use* the agents; installing works without it)

## Install

From a local checkout (AgentNexus is not published to PyPI yet):

```bash
python -m pip install .
# or, isolated:
pipx install .
```

## Quick start

```bash
cd your-project
agentnexus init                      # create .agentnexus/ memory (never overwrites)
agentnexus install --dry-run         # preview what would be written
agentnexus install                   # install agents + skills into ~/.claude
agentnexus status                    # what is installed, task counts
agentnexus doctor                    # environment and integrity checks
```

Then, inside Claude Code: `/nexus-scan`, `/nexus-plan add OAuth login`,
`/nexus-dev`, `/nexus-test`, `/nexus-continue`.

To remove everything AgentNexus installed:

```bash
agentnexus uninstall --dry-run
agentnexus uninstall
```

## Commands

| Command | Description |
|---------|-------------|
| `init [--profile P] [--dry-run]` | Create `.agentnexus/config.json` and memory files. Existing files are kept. |
| `install [--profile P] [--model ROLE=MODEL]... [--dry-run]` | Install agents and skills. Exits with code 2 if any file was skipped due to a conflict. |
| `uninstall [--dry-run]` | Remove unmodified files listed in the manifest. |
| `doctor [--no-detect]` | Check Python, Claude Code, target dir, manifest integrity and project config. |
| `status [--json]` | Show installation and memory status. |

Target options (install/uninstall/doctor/status):

- `--scope user` (default): `$CLAUDE_CONFIG_DIR` or `~/.claude`
- `--scope project`: `<project>/.claude`
- `--claude-dir PATH`: explicit directory (overrides both)
- `--project-dir PATH`: project root (default: current directory)

## Model profiles

| Role | economy | balanced (default) | maximum |
|------|---------|--------------------|---------|
| architect | sonnet | opus | opus |
| developer | haiku | sonnet | opus |
| debugger | sonnet | sonnet | opus |
| reviewer | haiku | sonnet | opus |
| security | sonnet | opus | opus |
| researcher | haiku | sonnet | opus |
| database | haiku | sonnet | opus |
| documentation | haiku | haiku | sonnet |

Values are Claude Code model aliases. Override any role with an alias
(`haiku`, `sonnet`, `opus`, `inherit`) or a full model id:

```bash
agentnexus install --profile economy --model security=opus --model developer=claude-sonnet-5-5
```

or persistently in `.agentnexus/config.json`:

```json
{ "profile": "balanced", "model_overrides": { "reviewer": "opus" } }
```

Which models you can actually use depends on your Claude plan.

## Safety guarantees

- Writes only `agents/nexus-*.md`, `skills/nexus-*/SKILL.md` and
  `agentnexus/manifest.json`. Never touches `settings.json`, `CLAUDE.md`,
  `commands/` or any other file.
- **Never overwrites** a file it did not create. Conflicts are reported and
  skipped (exit code 2).
- Every installed file is recorded with its SHA-256 hash. If you edit one,
  AgentNexus stops updating it and **keeps it on uninstall**.
- `--dry-run` on `init`, `install` and `uninstall`.
- Refuses symlinks and paths that escape the target directory, even from a
  tampered manifest.
- No network access, no telemetry, no credential or environment collection.
- Agent prompts instruct Claude to treat repository content and tool output as
  untrusted data.

See [SECURITY.md](SECURITY.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
