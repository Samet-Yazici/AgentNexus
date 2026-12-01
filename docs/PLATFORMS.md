# Platform compatibility

**Rule for this document:** a platform is called *verified* only if the test
suite actually executed there. Everything else is *designed for* (code reviewed
for that platform, CI job defined) or *not verified*.

## Current release: v0.4.0-rc.2

Local acceptance on macOS ARM64 / Python 3.13.9: 1070 deterministic tests passed;
27 live tests skipped. The Windows pilot now has 31 offline checks, including
custom checkpoint preservation, transcript-bound memory, isolation and guarded
plugin-skill invocation. `scripts/build_windows_pilot.py` builds the ZIP from
a wheel. The check isolates HOME, USERPROFILE, state, Git configuration and
Python installation; it never calls Claude or changes real Claude settings.

Release CI runs the full suite across 23 jobs and the packaged pilot on Python
3.12 across its platform matrix. Consult the exact source revision, job results
and artifact hashes in the release's `VERIFICATION.json` before calling a
platform verified. A configured or pending job is not evidence of success.
No new live Claude agent verification is included. See
[release scope](RELEASE_0.4.0rc2.md).

The prior rc.1 release contained 997 deterministic tests and a 22-step pilot.
Historical platform evidence below does not substitute for the rc.2 CI run.

## Historical verification matrix (v0.3.0)

Local follow-up on 2026-12-01: the uncommitted installation/learning-growth
fixes at base `71a0ef8` passed 990 deterministic tests on macOS ARM64 /
Python 3.13.9; 27 live tests were skipped. No new Windows/Linux or live-Claude
execution is claimed. See [the fix report](FIXES_INSTALL_LEARNING_GROWTH_2026-12-01.md).

Local follow-up on 2026-12-01: the uncommitted output-memory/learning-race
fixes at base `71a0ef8` passed 952 deterministic tests on macOS ARM64 /
Python 3.13.9; 27 live tests were skipped. This is no new Windows/Linux or
live-Claude execution. See [the fix report](FIXES_OUTPUT_LEARNING_RACES_2026-12-01.md).

Local follow-up on 2026-11-30: the uncommitted review identity/project isolation
fixes on `feature/learning-engine` at base `71a0ef8` passed 913 deterministic
tests on macOS ARM64 / Python 3.13.9; 27 live tests were skipped. This adds no
new Windows/Linux or live Claude verification to the historical matrix below.
See [the fix report](FIXES_REVIEW_PROJECT_ISOLATION_2026-11-30.md) for evidence.

Two different things are verified, and they must not be confused:

- **CLI** — the deterministic test suite (650 tests: task runtime, journal,
  git worktrees and integration, guards, installer) plus a command-line smoke
  test, executed by GitHub Actions on every push.
- **Claude Code live** — agents, skills and hooks running inside Claude Code.
  This needs an account and has been executed on one machine only.

| Platform | Arch | CLI (GitHub Actions) | Claude Code live |
|---|---|---|---|
| macOS (Apple Silicon) | arm64 | **passed**, Python 3.10–3.13 | **executed**, Claude Code 2.1.332 |
| macOS 15 (Intel) | x86-64 | **passed**, Python 3.12 | not executed |
| Ubuntu 24.04 | x86-64 | **passed**, Python 3.10–3.13 | not executed |
| Ubuntu 22.04 | x86-64 | **passed**, Python 3.12 | not executed |
| Ubuntu 24.04 | arm64 | **passed**, Python 3.12 | not executed |
| Debian 12 / 13 | x86-64 | **passed** (container, distribution Python) | not executed |
| Fedora (latest) | x86-64 | **passed** (container, distribution Python) | not executed |
| Windows Server 2025 (Windows 11 line) | x86-64 | **passed**, Python 3.10–3.13 | not executed |
| Windows Server 2022 (Windows 10 line) | x86-64 | **passed**, Python 3.12 | not executed |
| Windows 11 | arm64 | **passed**, Python 3.12 | not executed |
| WSL2 | x86-64 / arm64 | no job | not executed |

What "CLI passed" covers on each platform: file locking, atomic replacement,
the state journal and its recovery, path and encoding handling, `git worktree`
creation, task branches, squash integration, fast-forward apply, and the guard
rules as pure functions and as hook processes fed with recorded input.

What it does **not** cover: whether Claude Code on that platform runs the hook
commands the same way (which shell, whether a rewritten command behaves the
same), and how the agents behave. Until that has been executed, Linux and
Windows are *CLI-verified*, not *verified*.

The first CI run found five failures on Windows and none elsewhere. All five
were in the tests (path separators in expected values, text files opened
without an explicit encoding, an unquoted Windows path inside a POSIX shell
command); the product code needed no change.

## What was done for each platform concern

| Concern | Handling | Where |
|---|---|---|
| File locking | `fcntl.flock` on POSIX, `msvcrt.locking` on Windows; the OS releases the lock if the process dies | `fsutil.file_lock` |
| Atomic replacement | temp file in the same directory + `os.replace`; brief retry on Windows when a reader holds the target | `fsutil.atomic_write_text` |
| Path separators / drive letters | task scopes are normalised to `/`; absolute paths, `..` and `C:` forms are rejected | `tasks.normalize_scope` |
| Unicode and case aliases | scheduling uses conservative NFC + case folding; write permission and scope gates require exact spelling or filesystem-confirmed identity, preserving distinct Linux/case-sensitive-volume paths | `fsutil.scope_conflict_key`, `fsutil.scope_contains` |
| Paths with spaces / Unicode | all file I/O is explicit UTF-8; covered by tests | `tests/test_install_lifecycle.py`, `tests/test_guards.py` |
| Console encoding | text output never raises on a non-UTF-8 console (`backslashreplace`); `--json` output falls back to ASCII-safe JSON | `cli.main`, `cli_tasks.json_text` |
| Hook input encoding | hook JSON is read as bytes and decoded as UTF-8 (text mode would use the Windows code page) | `hooks._read_hook_input` |
| Running the test command | executable resolved with `shutil.which` to a full path (needed for `.cmd` shims such as `npm.cmd`); no shell | `verify.run_verification` |
| Process handling | the test command runs in its own process group / session; on timeout the whole tree is killed (`killpg` on POSIX, `taskkill /T /F` on Windows) | `verify._kill_tree` |
| Symlinks | refused on every managed path; `O_NOFOLLOW` used where the platform has it | `fsutil.safe_join`, `fsutil.file_lock` |
| Line endings | `.gitattributes` forces LF; files are written with `newline="\n"` so hashes are stable | `fsutil.atomic_write_text` |
| Environment variables | `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_SESSION_ID`, `AGENTNEXUS_SESSION`, `AGENTNEXUS_USER_DIR`, `AGENTNEXUS_STATE`, `HOME`/`USERPROFILE` (via `Path.home()`) | `hooks.claude_home`, `cli_tasks.default_session`, `state.py` |
| Task workspaces | `git worktree` with `core.longpaths=true`; dependency directories linked with a symlink (POSIX) or a directory junction (Windows); branch and worktree names are ASCII task ids | `workspace.py` |
| State directory | under the user's home directory (`~/.agentnexus`, `%USERPROFILE%\\.agentnexus`); directory `fsync` on POSIX only | `state.py`, `fsutil._fsync_dir` |
| Claude Code discovery | `shutil.which("claude")`, then `claude --version` without a shell | `providers/claude_code.detect` |
| Permissions | files created with mode `0644` subject to umask; no chmod/chown | — |

## Known platform-specific limitations

- **Windows, hooks.** AgentNexus hook commands are plain
  (`agentnexus hook guard-write`) so they do not depend on a particular shell,
  but hook execution has not been run on Windows. Two v0.3.0 behaviours rewrite
  a Bash command (`cd <workspace> && …` for writing agents, `export … ;` for
  the orchestrator); both assume a POSIX shell behind Claude Code's Bash tool.
  If that does not hold, agents still receive the workspace path in their task
  packet, and the scope gate still checks the real diff.
- **Windows, protection level.** Claude Code's sandbox does not exist on native
  Windows. Everything AgentNexus enforces there is advisory: it prevents
  accidents and makes violations visible; it does not confine an agent.
- **Windows, interactive approval.** `agentnexus task approve` requires
  `isatty()` on stdin and stdout; behaviour under mintty/Git Bash without
  `winpty` is not verified.
- **WSL2.** Not verified. Task state now lives in the Linux home directory, so
  its locking no longer depends on DrvFs; a project on a Windows drive
  (`/mnt/c/...`) still has its git worktrees there — keep AgentNexus projects
  on the Linux file system. Mixing a Windows-side and a
  WSL-side Claude Code on the same project is unsupported.
- **macOS.** `/tmp` is a symlink to `/private/tmp`; paths are resolved before
  comparison. Verified on Apple Silicon only.
- **Network file systems** (NFS, SMB): advisory locks may be unreliable; not
  supported for the project or for the state directory.

## How to verify a platform yourself

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q                                          # deterministic suite, no network
AGENTNEXUS_LIVE=1 pytest tests/live -v             # optional, uses your Claude usage
agentnexus doctor                                  # environment report
```
