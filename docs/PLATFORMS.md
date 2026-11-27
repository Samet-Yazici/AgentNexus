# Platform compatibility

**Rule for this document:** a platform is called *verified* only if the test
suite actually executed there. Everything else is *designed for* (code reviewed
for that platform, CI job defined) or *not verified*.

## Verification matrix (v0.2.1)

| Platform | Arch | Deterministic suite | Live Claude Code tests | Status |
|---|---|---|---|---|
| macOS 27 (Apple Silicon) | arm64 | **executed**, Python 3.13.9 — all pass | **executed**, Claude Code 2.1.332 | **Verified** |
| macOS (Intel) | x86-64 | not executed | not executed | Designed for; CI job `macos-15-intel` defined |
| Ubuntu 22.04 / 24.04 | x86-64 | not executed | not executed | Designed for; CI jobs defined |
| Ubuntu 24.04 | arm64 | not executed | not executed | Designed for; CI job `ubuntu-24.04-arm` defined |
| Debian 12 / 13 | x86-64 | not executed | not executed | Designed for; CI container jobs defined |
| Fedora (latest) | x86-64 | not executed | not executed | Designed for; CI container job defined |
| Windows 10 / Server 2022 | x86-64 | not executed | not executed | Designed for; CI job `windows-2022` defined |
| Windows 11 / Server 2025 | x86-64 | not executed | not executed | Designed for; CI job `windows-2025` defined |
| Windows 11 | arm64 | not executed | not executed | Designed for; CI job `windows-11-arm` defined |
| WSL2 | x86-64 / arm64 | not executed | not executed | **Not verified**, no CI job (see below) |

The GitHub Actions workflow (`.github/workflows/ci.yml`) defines these jobs, but
**the repository has not been pushed, so none of them has run** for v0.2.x. No
Docker or Podman was available on the development machine, so Linux could not
be exercised locally either. Python 3.10, 3.11, 3.12 and 3.13 have executed the
deterministic suite on macOS arm64 (560 passed each); on every other platform
they are only in the CI matrix.

## What was done for each platform concern

| Concern | Handling | Where |
|---|---|---|
| File locking | `fcntl.flock` on POSIX, `msvcrt.locking` on Windows; the OS releases the lock if the process dies | `fsutil.file_lock` |
| Atomic replacement | temp file in the same directory + `os.replace`; brief retry on Windows when a reader holds the target | `fsutil.atomic_write_text` |
| Path separators / drive letters | task scopes are normalised to `/`; absolute paths, `..` and `C:` forms are rejected | `tasks.normalize_scope` |
| Case-insensitive file systems | scope overlap and write-guard comparisons are case-folded (conservative on Linux) | `tasks.scopes_overlap`, `guards.check_write` |
| Paths with spaces / Unicode | all file I/O is explicit UTF-8; covered by tests | `tests/test_install_lifecycle.py`, `tests/test_guards.py` |
| Console encoding | text output never raises on a non-UTF-8 console (`backslashreplace`); `--json` output falls back to ASCII-safe JSON | `cli.main`, `cli_tasks.json_text` |
| Hook input encoding | hook JSON is read as bytes and decoded as UTF-8 (text mode would use the Windows code page) | `cli_runtime._read_hook_input` |
| Running the test command | executable resolved with `shutil.which` to a full path (needed for `.cmd` shims such as `npm.cmd`); no shell | `verify.run_verification` |
| Process handling | the test command runs in its own process group / session; on timeout the whole tree is killed (`killpg` on POSIX, `taskkill /T /F` on Windows) | `verify._kill_tree` |
| Symlinks | refused on every managed path; `O_NOFOLLOW` used where the platform has it | `fsutil.safe_join`, `fsutil.file_lock` |
| Line endings | `.gitattributes` forces LF; files are written with `newline="\n"` so hashes are stable | `fsutil.atomic_write_text` |
| Environment variables | `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_SESSION_ID`, `AGENTNEXUS_SESSION`, `HOME`/`USERPROFILE` (via `Path.home()`) | `cli_runtime.claude_home`, `cli_tasks.default_session` |
| Claude Code discovery | `shutil.which("claude")`, then `claude --version` without a shell | `providers/claude_code.detect` |
| Permissions | files created with mode `0644` subject to umask; no chmod/chown | — |

## Known platform-specific limitations

- **Windows, hooks.** Claude Code runs hook commands through Git Bash when it
  is installed and through PowerShell otherwise. AgentNexus hook commands are
  plain (`agentnexus hook guard-write`) so they are valid in both, but this has
  not been executed on Windows.
- **Windows, sandbox.** Claude Code's Bash sandbox is not supported on native
  Windows (it is on WSL2). The guard hooks are the only AgentNexus-side
  protection there.
- **Windows, interactive approval.** `agentnexus task approve` requires
  `isatty()` on stdin and stdout; behaviour under mintty/Git Bash without
  `winpty` is not verified.
- **WSL2.** Not verified. A project on a Windows drive (`/mnt/c/...`) uses
  DrvFs, where `flock` semantics differ from native Linux file systems; keep
  AgentNexus projects on the Linux file system. Mixing a Windows-side and a
  WSL-side Claude Code on the same project is unsupported.
- **macOS.** `/tmp` is a symlink to `/private/tmp`; paths are resolved before
  comparison. Verified on Apple Silicon only.
- **Network file systems** (NFS, SMB): advisory locks may be unreliable; not
  supported for `.agentnexus/`.

## How to verify a platform yourself

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q                                          # deterministic suite, no network
AGENTNEXUS_LIVE=1 pytest tests/live -v             # optional, uses your Claude usage
agentnexus doctor                                  # environment report
```
