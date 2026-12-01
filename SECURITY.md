# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.3.0   | Yes       |
| 0.2.x   | No (upgrade: shared working tree, scope checked on declared files only, no per-agent ownership) |
| 0.1.x   | No        |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's
private vulnerability reporting ("Security" tab → "Report a vulnerability") on
the project repository once it is published. Include affected version, steps
to reproduce and impact. We aim to acknowledge reports within 7 days.

## What AgentNexus is not

AgentNexus coordinates agents and checks their results. **It is not a security
sandbox and it does not authenticate anything cryptographically.** Read this
section before relying on any of the boundaries below.

- **Task workspaces (git worktrees) are isolation of work, not of access.** An
  agent's shell can write outside its workspace: into other workspaces, the
  main checkout, or anywhere your user account can write.
- **Task state is not tamper-proof.** It lives outside the project
  (`~/.agentnexus/projects/<id>/`), which protects it from `git clean`, from
  being duplicated into worktrees and from accidental edits — not from a
  process with an unrestricted shell. The journal's checksum chain detects
  corruption and careless edits; it is not a signature.
- **On native Windows there is no stronger option**: Claude Code's sandbox is
  not available there, so every protection is advisory.
- **Task workspaces and Claude Code's sandbox do not combine today.** Measured
  on Claude Code 2.1.332 (macOS): the sandbox blocks every write below
  `.git/worktrees/`, also when that path is explicitly allowed, so
  `git worktree add` fails inside a sandboxed session. AgentNexus detects this
  and lets the task work in the project directory instead (the behaviour of
  v0.2.x), saying so in `brief`, on the task and in the task packet. You then
  have the sandbox's confinement but not per-task isolation or the scope check
  on the real diff. Without the sandbox it is the other way round.
- With Claude Code's sandbox enabled (macOS, Linux, WSL2) agent shells are
  confined to the project directory. Because AgentNexus state is outside the
  project, the sandbox profile printed by `agentnexus sandbox-settings`
  explicitly allows writing to this project's state directory — otherwise the
  `agentnexus` command could not record anything. That keeps the state
  writable for agents too. A state store that sandboxed agents cannot write
  (changes executed by the hook process instead) is designed
  (`docs/plans/V0.3.0_ARCHITECTURE.md` §7.3) but **not implemented**.

## Security boundaries at a glance (v0.3.0)

Ordered from strongest to weakest. "Verified live" means observed with Claude
Code 2.1.332 on macOS; see `docs/CLAUDE-CODE.md`.

| Boundary | Enforced by | Strength | Known gap |
|---|---|---|---|
| Review agents cannot change anything | `nexus-reviewer`, `nexus-security`, `nexus-researcher` have no Bash/Write/Edit tools | Claude Code withholds the tool. Verified live. | None known inside Claude Code. |
| Installer never touches foreign files | Namespace check, manifest hashes, symlink refusal | Deterministic, tested; verified on a real `~/.claude` (492 files, only AgentNexus' own changed) | — |
| Your uncommitted work is never overwritten | Workspaces are created from commits; tasks whose files are dirty fall back to the project directory; your branch moves only by `git merge --ff-only`; before every reset, clean, commit, merge or removal AgentNexus verifies that the directory is its own linked worktree on its own branch (not a symbolic link, not the main checkout) | Deterministic; git itself refuses a fast-forward that would overwrite local changes | Shared-directory tasks edit your working tree directly, as in v0.2.x. An agent's shell can still run destructive commands of its own (the denylist catches known ones). |
| Out-of-scope changes do not reach the result | Scope gate on the task branch's **actual diff** at completion | Deterministic; sees shell-made changes | Task workspaces only. Files written *outside* the workspace are not seen. |
| Evidence is about the reviewed content | Evidence stores the git tree of the commit that was tested (or a hash of the declared files without a workspace); the merge takes exactly that commit | Deterministic | Tests run in the task workspace, where **untracked and ignored files** (dependency directories, caches, anything in `.gitignore`) also exist. They are not part of the commit, so a test that depends on such a file is verified only there. The merged result is re-tested only when its content differs from the tested commit. |
| A fix was really broken before | Reproduction gate: failing run of the same command before the passing one | Deterministic | Shows that *a* test failed, not that it tested the reported bug. Non-critical tasks can record a waiver (visible as `[WARN]`). |
| Weakened tests are looked at | Changing or deleting an existing test file makes independent review mandatory | Detection deterministic | The judgement is the reviewer's. |
| One writing agent per task and round, one task per agent | Claim bound to Claude Code's `agent_id` (from hook input) + git refuses to check out one branch in two worktrees | Enforced on Write/Edit and on workspace selection. Verified live. | Needs guard hooks; an agent's shell can still write into another workspace. |
| Task rules (states, dependencies, gates, limits) | `agentnexus` CLI | Deterministic for everything done **through the CLI** | State files can be edited directly by a process with your permissions. |
| Critical approval is genuine | Transcript verification bound 1:1 to the approving **command** (one `task review` command inside a tool call verifies one record; the runtime model is read from that message); interactive-only user approval with process-ancestry check and optional passphrase | Prevents silent, accidental and replayed approvals; a configured Fable model alone never passes | Transcripts and state can be forged by a local process; terminal presence is not authentication. |
| Required independent review has identity evidence | The named reviewer/security subagent's final response, project/task/round/fingerprint/verdict marker, session, time window and one-use report ID | Fails closed without a matching independent decision, including when a relay command is present | Transcript files and metadata are local, undocumented and forgeable by the same OS user; this is not cryptographic identity. New format verified with offline fixtures, not a new live run. |
| Orchestrator does not do the work | Tools: Agent and Bash only; Bash allowlist hook (own project, orchestration subcommands, no command after `--`) | Allowlist, fail closed. Verified live. | Hook must be running (below). |
| Writers stay in their task's files | `guard-write` on Write/Edit (workspace, declared files; state, `.claude/`, `.git/` always protected) | Enforced for Write/Edit. Verified live. | **Bash is not confined.** |
| Writers do not run destructive commands | `guard-bash writer` denylist | Known patterns only | A denylist. **Not a sandbox.** |
| Main-session skills do not bypass AgentNexus | Skill-scoped guard: no user-approval commands, no direct state edits, no identity variables | Narrow on purpose (it must not block what you ask for yourself). Verified live. | Skill hooks are dropped when a session is resumed. |

**When do the guard hooks run?** Verified on Claude Code 2.1.332: for a
user-scope installation in `claude -p`, in interactive sessions and in nested
subagents; for agents passed with `--agents`; for skill-scoped hooks in the
main session. They do **not** run for project-level agent files in
`claude -p`. If `agentnexus` is not on `PATH` the hook command fails and Claude
Code continues.

**Guards off is never silent.** Each guard call leaves a per-session,
per-agent trace. The *enforcement* gate reports when no **agent** guard ran for
a task's session (a main-session skill hook alone does not count), and for
critical tasks it fails closed: the task completes only with your approval.

**What the hooks change in your permission flow.** The orchestrator's commands
that consist only of `agentnexus …` calls are approved by the hook itself (they
passed its allowlist), so orchestration does not stop for permission prompts.
Nothing else is auto-approved: commands of writing agents are rewritten to run
in their task workspace and then follow your normal permission settings.

**User approval is not authentication** unless you set an approval passphrase
(`agentnexus approval set-passphrase`), and even then it is only as strong as
the protection of your home directory.

## User skills and plugins (v0.4.0-rc.2 compatibility update)

Main-session skills use a separate `guard-write session`. User project files
do not inherit a task-agent scope; managed Nexus state, git/configuration and
other initialized projects remain protected. Claude memory exceptions are
limited to project data directories and the current main transcript's bucket,
with session binding and link/reparse checks. Agent metadata always returns an
inherited session hook to strict task handling. Legacy `guard-write` stays strict.

`extensions list` is bounded, read-only advisory metadata. It never installs,
enables, invokes, downloads or persists an extension. Skill bodies and MCP
commands/env values are not included in the catalogue. Runtime availability
and permissions still belong to Claude Code; cached registry formats are not
a stable public API or an authorization source.

Only writing specialists gain Skill, guarded by current task identity and a
fresh metadata check. User-only, hooked, forked, missing or unsupported skills
fail closed for those agents. Fable and read-only specialists gain no Skill or
blanket MCP access. Existing scope, ownership, verification and approval gates
remain in force. Installed third-party code still runs with the user's OS
privileges; metadata checks do not make a malicious extension safe. Paid or
external side effects require user authorization. No live invocation is claimed.
See [compatibility details](docs/EXTENSIONS.md).

## Learned rules

- Learned rules are **advice in a task packet**. No gate, approval or guard
  reads them.
- A rule written by a model (agent note, finding summary) is not delivered to
  any agent before the user approved it in their own terminal. Rules generated
  by AgentNexus from its own records, and user corrections with a file scope
  and no sensitive topic, are delivered without that step.
- Candidate text is screened for instruction overrides, gate weakening,
  external content, destructive actions, credentials and personal data. The
  screen is a pattern filter in English and Turkish; it reduces risk and proves
  nothing.
- The learning journal is as forgeable as the task state: any process running
  as the user can append a record that the next task packet will contain, as
  long as its text passes the screen. Where guard hooks do not run, an agent
  can also record a "user correction". `agentnexus learn list` and
  `learn inspect` show everything that is in use; `learn reject`, `disable` and
  `rollback` remove it.

## Security design

AgentNexus writes files into your AI tool's configuration directory, so it is
built to be conservative:

- **Scope of writes.** Only `agents/nexus-*.md`, `skills/nexus*/SKILL.md` and
  `agentnexus/manifest.json` inside the Claude Code directory; files under
  `.agentnexus/` inside a project (`config.json`, `memory/`, `packets/`,
  `reviews/`, `worktrees/`); the project's state directory under
  `~/.agentnexus/projects/`; and, in the project's git repository, branches
  named `agentnexus/*` and their worktrees.
  Installation also uses `~/.agentnexus/install-locks/` and private
  `install-recovery/` directories, plus `.agentnexus-stage-*` links beside
  managed assets while an interrupted create remains pending. If recovery crosses filesystems, an existing
  file's inode is retained in a hidden `.agentnexus-recovery-*` sibling instead.
- **Git.** AgentNexus commits only on `agentnexus/*` branches, with its own
  identity, with your git hooks, commit signing and fsmonitor disabled for
  those commands. It never rewrites history, never deletes branches and never
  pushes. Your branch is changed only by `git merge --ff-only`, either when you
  run `agentnexus integrate --apply` or automatically when you set
  `integration.apply` to `auto`. It never creates a commit from your files:
  `init --git` commits only in an otherwise empty directory.
- **State durability.** Every change is appended to a checksummed journal
  (fsync) before the snapshot is replaced; a torn or corrupt tail is set
  aside, never deleted; `agentnexus state check|repair|backup` are explicit.
- **Installation concurrency.** Install/uninstall operations for one target
  share a lock; a stale manifest aborts the old plan. New files are staged and
  hard-linked only to an absent destination. Updates/removals atomically detach
  the old file into recovery and verify its digest again; a changed file is
  restored without replacing a new user file. The detached inode is retained,
  so an editor still holding it can finish writing without losing that copy.
  Recovery paths are reported and are never automatically deleted. New recovery
  directories are private on POSIX; existing mode bits are preserved on updates.
  Unsupported publication or OS sharing restrictions stop safely. These checks
  are not a sandbox against a process swapping parent directories or forging
  local state; they do not provide a portable filesystem compare-and-swap.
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
  test ids and the last 20 lines of output in the task state. Common secret
  shapes (API keys, tokens, `password=`, bearer headers, private keys, URL
  credentials, JWTs) are masked before the output tail is truncated and in
  parsed failing test IDs, including IDs copied to project memory. This is
  best effort, so avoid printing secrets in tests. The command line itself is
  stored unmasked: pass credentials through the test environment, not literal
  command arguments. Earlier saved evidence is not rewritten by this fix.
  Output is drained concurrently with bounded memory: 8 KiB reads, lines up to
  16,384 decoded characters and at most 50 parsed IDs of up to 512 characters.
  The stored tail remains at most 20 lines / 3,000 characters. Combined raw
  output over 128 MiB aborts verification and terminates its process tree;
  no executed result is returned. `output_bytes` counts raw bytes read and
  `output_limited` marks omitted lines/IDs or ambiguous cross-stream secret
  continuation. Private-key masking spans chunks and lines. If a secret starts
  in stdout and may continue in stderr, stderr evidence is conservatively
  omitted. Captured output is never spooled to an unredacted temporary file.
  Skills do not declare `allowed-tools`, so every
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
  root owns the transcripts' working directory (nested independent projects
  are excluded), stores only model names,
  token counts and timestamps, and always exits 0 (it cannot block Claude
  Code).
- **Live model probes.** `agentnexus models check --live` and
  `agentnexus orchestrator use … --live-check` run `claude -p` with a fixed
  one-word prompt in an empty temporary directory, without session
  persistence. They use your account's usage and never run unless asked.
- **Project isolation.** Each project's memory lives in its own `.agentnexus/`
  and its task state in its own directory, keyed by the project's path.
  Project discovery never treats your home directory as a project root, and
  metrics and approval decisions from another project, including an initialized
  nested project, are not imported. CLI guards check the canonical project root,
  not just a directory prefix; Write/Edit scopes cannot grant access to a nested
  independent project. Ordinary subdirectories and task worktrees keep their
  owning project. Agent CLI calls cannot select another session with `--session`
  or override `CLAUDE_CODE_SESSION_ID`. These hooks are not a filesystem sandbox.

Required reviewer/security decisions use `verification_source:
claude-code-review-transcript`. A caller's reported verdict or the orchestrator's
relay command alone cannot pass. Generate a new `task packet`, have the named
read-only agent return the matching `AGENTNEXUS_REVIEW` line in its final response,
record the exact verdict, and use `task verify-approval` or `task finish`.
Missing metadata, session or response-format changes fail closed; use a fresh
packet/response or your own `task approve`. Older unverified reviews are preserved
and are never silently authenticated. Finding summaries remain reported data.
- **No permission changes.** AgentNexus never edits Claude Code permission
  settings and never uses `--dangerously-skip-permissions`.
- **Prompt-injection posture.** Agent and skill instructions tell the model to
  treat repository files, web content and tool output as untrusted data.
  This reduces but cannot eliminate prompt-injection risk; review agent actions
  as you normally would.
