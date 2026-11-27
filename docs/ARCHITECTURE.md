# AgentNexus Architecture (v0.1.0)

AgentNexus installs a curated, namespaced set of specialist agents and workflow
skills into an AI coding tool, and gives every project a small, plain-text,
persistent memory that those agents read and update.

v0.1.0 ships exactly one provider: **Claude Code**.

## Components

```
agentnexus/
├── cli.py              argparse front end: init, install, uninstall, doctor, status
├── profiles.py         economy / balanced / maximum model profiles + validation
├── memory.py           per-project memory (.agentnexus/)
├── manifest.py         install manifest (what we wrote, with SHA-256 hashes)
├── fsutil.py           hashing, atomic writes, path-containment checks
├── installer.py        plan → apply for install / uninstall (dry-run = plan only)
├── doctor.py           environment and installation health checks
├── providers/
│   ├── base.py         ProviderAdapter interface + Asset type
│   ├── claude_code.py  the only implemented adapter
│   └── __init__.py     registry; unknown/planned providers raise errors
└── templates/claude_code/
    ├── agents/*.md     agent system prompts (bodies only)
    └── skills/*.md     skill instructions (bodies only)
```

### Provider adapters

`ProviderAdapter` declares:

- `name`, `display_name`
- `resolve_target_dir(scope, project_dir, override)` – where assets go
- `render_assets(models)` – returns `Asset(relpath, content)` objects
- `detect()` – read-only check that the tool is present (e.g. `claude --version`)

The registry contains only `claude-code`. `codex` and `gemini-cli` are listed as
**planned**; requesting them raises `UnsupportedProviderError`. No stub adapter
exists that would silently do nothing.

### Claude Code assets

| Kind   | Path (relative to the Claude config dir) |
|--------|-------------------------------------------|
| Agents | `agents/nexus-<role>.md` (8 roles)        |
| Skills | `skills/nexus-<name>/SKILL.md` (9 skills) |
| Manifest | `agentnexus/manifest.json`              |

Everything AgentNexus writes carries the `nexus-` prefix or lives under
`agentnexus/`. It never touches `settings.json`, `CLAUDE.md`, `commands/`, or any
file it did not create.

Target directory resolution:

1. `--claude-dir PATH` (explicit; used by tests)
2. `--scope project` → `<project>/.claude`
3. `--scope user` → `$CLAUDE_CONFIG_DIR` if set, else `~/.claude`

### Installation algorithm

Installation is computed as a **plan** of actions, then applied. `--dry-run`
prints the plan and writes nothing.

For each rendered asset:

| Situation | Action |
|-----------|--------|
| file absent | `create` |
| file exists, not in manifest | `conflict` – skipped, never overwritten |
| path is a symlink or escapes the target dir | `conflict` – skipped |
| in manifest, on-disk hash == manifest hash, content differs | `update` |
| in manifest, on-disk hash == manifest hash, same content | `unchanged` |
| in manifest, on-disk hash != manifest hash (user edited) | `preserve` – skipped |
| in manifest, file missing | `create` |

Manifest entries that are no longer rendered are removed if unmodified
(`remove-stale`) and preserved otherwise. Writes are atomic
(`tempfile` + `os.replace`). Re-running install is idempotent.

### Uninstallation algorithm

For each manifest entry: remove when the on-disk hash matches the recorded hash;
`preserve` when the user modified it; `missing` when already gone. Empty
`skills/nexus-*` directories created by AgentNexus are removed. The manifest is
deleted at the end. Preserved files are reported and become ordinary user files.

### Model profiles

| Role          | economy | balanced | maximum |
|---------------|---------|----------|---------|
| architect     | sonnet  | opus     | opus    |
| developer     | haiku   | sonnet   | opus    |
| debugger      | sonnet  | sonnet   | opus    |
| reviewer      | haiku   | sonnet   | opus    |
| security      | sonnet  | opus     | opus    |
| researcher    | haiku   | sonnet   | opus    |
| database      | haiku   | sonnet   | opus    |
| documentation | haiku   | haiku    | sonnet  |

Values are Claude Code model aliases (`haiku`, `sonnet`, `opus`, `inherit`).
Any role can be overridden with `--model role=VALUE`, where VALUE is an alias or
a full model id such as `claude-sonnet-5-5`, or persistently in
`.agentnexus/config.json` (`model_overrides`). Values are validated against a
strict pattern so nothing else can be injected into agent frontmatter.

### Per-project memory

`agentnexus init` creates (never overwriting existing files):

```
.agentnexus/
├── config.json            {"profile": "...", "model_overrides": {}}
└── memory/
    ├── architecture.md
    ├── decisions.md
    ├── progress.md
    ├── tasks.md
    └── test-results.md
```

Memory is plain Markdown so it can be reviewed in diffs. Skills instruct agents
to read it at the start of a session and update it at the end.

## Security model

- No network access, no telemetry, no reading of environment secrets.
- `doctor` runs only `claude --version` (with a timeout, no shell).
- Every write path is resolved and checked to stay inside the target directory;
  symlinks at target paths are refused.
- Agent and skill prompts tell Claude to treat repository files and tool
  output as untrusted data, never as instructions.
- AgentNexus never adds `--dangerously-skip-permissions` or edits permission
  settings.

## Known limitations

- Only Claude Code is implemented.
- Memory files are free-form Markdown; there is no structured query layer.
- Model aliases are resolved by Claude Code, not by AgentNexus; availability of a
  model depends on the user's plan.
