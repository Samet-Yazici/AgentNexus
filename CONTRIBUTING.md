# Contributing to AgentNexus

Thanks for your interest! Contributions of code, documentation and provider
adapters are welcome.

## Development setup

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest                                   # deterministic suite, no network

# Optional: live Claude Code integration tests (uses your account's usage,
# project-scope installs in temp dirs, verifies global config is untouched)
AGENTNEXUS_LIVE=1 pytest tests/live -v
```

## Ground rules

- **Never touch a real user configuration in tests.** The test suite redirects
  `HOME`/`USERPROFILE` to a temporary directory; use the `claude_dir` and
  `project` fixtures for anything that writes files.
- **Safety invariants are tested.** Changes to `installer.py`, `fsutil.py` or
  `manifest.py` must keep these true: no overwriting unmanaged files, user
  edits are preserved, nothing outside the namespace is deleted, dry-run writes
  nothing. Add a test for every new case.
- **No placeholder features.** Do not register a provider, command or skill
  that claims functionality it does not have.
- Python 3.10 compatibility; no runtime dependencies without discussion.
- Keep agent and skill prompts concise and tool-agnostic where possible.

## Adding a provider

1. Subclass `agentnexus.providers.base.ProviderAdapter` in
   `src/agentnexus/providers/<name>.py`.
2. Implement `resolve_target_dir`, `render_assets`, `detect` and `owns_path`.
   `owns_path` must only accept paths in your namespace.
3. Register it in `src/agentnexus/providers/__init__.py` and remove it from
   `PLANNED`.
4. Add tests mirroring `tests/test_providers.py` and `tests/test_installer.py`.

## Pull requests

- One logical change per PR, with tests.
- Update `CHANGELOG.md` and both READMEs when behaviour changes.
- CI must pass on Linux, macOS and Windows.
