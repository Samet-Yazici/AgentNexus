# Troubleshooting

Start with `agentnexus doctor` (add `--json` for a machine-readable report),
`agentnexus status` and, inside a project, `agentnexus brief`. None of them
writes anything.

## Installation

| Symptom | Cause | What to do |
|---|---|---|
| `/nexus` says the `agentnexus` tool is not on PATH | Claude Code's shell cannot find the CLI | Install with `uv tool install <path-to-checkout>` or `pipx install <path-to-checkout>` (not on PyPI), restart Claude Code, check `agentnexus doctor` → `agentnexus-cli` |
| `install` exits 2 and lists `conflict` | A file with a `nexus-…` name already exists and was not created by AgentNexus | It is never overwritten. Rename or remove your file, then re-run `install` |
| `doctor`: `user-modified[...]` | You edited an installed file | Intentional: AgentNexus keeps your edit and stops updating that file. Delete it and re-run `install` to get the shipped version back |
| `doctor`: `upgrade[...]` | Installed files are from an older AgentNexus | Run `agentnexus install` (your edited files are kept) |
| Install was interrupted (crash, Ctrl-C) | — | Run `agentnexus install` again; it resumes without conflicts |
| Installed in both user and project scope | Both exist | In that project the project copy wins; `status` marks the effective one. Remove one with `uninstall --scope …` if unintended |
| `status` shows nothing installed | Different config dir | Check `$CLAUDE_CONFIG_DIR`; `--scope project` installs live in `<project>/.claude` |

## Task state

Task state lives in `~/.agentnexus/projects/<id>/` by default (`tasks.json`
snapshot + `journal.jsonl`). `agentnexus state show` prints the location.

| Symptom | Cause | What to do |
|---|---|---|
| "Where is `tasks.json`?" after upgrading from v0.2.x | The first task command migrated it out of the project | `agentnexus state show`. The old files are in `.agentnexus/legacy/`, a copy in the state directory's `backups/`; `.agentnexus/STATE.md` points to the new place. `agentnexus state export` prints the board as JSON |
| `doctor`: `task-state-migration` | v0.2.x state is still in the project | Nothing to do: the next task command migrates it (validated, backed up, nothing deleted), or run `agentnexus state migrate` |
| `cannot write AgentNexus state in …` / `doctor`: `task-state … is not writable` | The session is sandboxed (or the home directory is read-only) and the state directory is outside the project | Start Claude Code with `claude --settings "$(agentnexus sandbox-settings)"`, which allows this project's state directory, **or** keep the state in the project: `agentnexus state location project` in your own terminal |
| `state check`: "journal has N byte(s) after the last valid record" | A write was interrupted, or the journal was damaged | `agentnexus state repair` — the damaged tail is moved to `journal.corrupt-<time>`, nothing is deleted |
| `state check`: "snapshot is behind the journal" | A crash between the journal append and the snapshot write | Nothing to do: the board is rebuilt from the journal on the next read; `state repair` rewrites the snapshot now |
| `state check`: "snapshot is ahead of the journal" | Journal records were lost or the file was cut | The next write re-seeds the journal from the snapshot. Take `agentnexus state backup` first if you want to keep the current files |
| `tasks.json is not valid JSON` / "neither snapshot nor journal is readable" | The files were edited by hand or are corrupt | With an intact journal the board is rebuilt from it (`agentnexus state repair` rewrites the snapshot). Otherwise restore `tasks.json` and `journal.jsonl` from a backup (`backups/` in the state directory holds the migration backup and those made with `agentnexus state backup`). AgentNexus will not guess |
| `'state location' … must be run by you in your own terminal` | Moving the authoritative state is a user decision | Run it in a normal terminal, not inside Claude Code, a script or a pipe |
| "timed out waiting for …tasks.lock" (or `git.lock`) | Another `agentnexus` process holds the lock — for `git.lock`, usually a long test run during `task finish` | Usually transient. If a process is stuck, end it; the OS releases the lock |

The journal's checksum chain detects corruption and careless edits. It is not
a signature and the state is not tamper-proof (see [SECURITY.md](../SECURITY.md)).

## Workspaces and integration

| Symptom | Cause | What to do |
|---|---|---|
| The task is completed but my files did not change | Verified work is on the branch `agentnexus/integration`; your branch is only updated on request | `agentnexus integrate` shows what is waiting; `agentnexus integrate --apply` fast-forwards your branch. To do this automatically: `agentnexus config set integration.apply auto` |
| `integrate --apply`: "not applied: …" (or `task finish`: "NOT applied to your branch: …" with `integration.apply = auto`) | Git refused the fast-forward: your branch has commits the integration branch lacks, or the update would overwrite uncommitted changes. In `auto` mode also: the project is on another branch than the one the task started from | Nothing in your working tree was changed. Commit or stash the files git names (or switch back to the base branch) and run `agentnexus integrate --apply`. If your branch moved on, the next `task begin` or `task finish` merges your commits into the integration branch first |
| `brief` / `doctor`: "shared project directory (…)" | Task worktrees cannot be used: not a git repository (or not its root), no commit yet, detached HEAD, submodules, Git LFS, sparse checkout, or `workspace.mode` is `shared` | Tasks then work directly in the project directory, as in v0.2.x: no isolation between tasks and no scope gate. Fix the stated reason to get worktrees (in an empty directory: `agentnexus init --git`) |
| `task begin`: "shared project directory (uncommitted changes in the task's files …)" | Workspaces are created from commits; AgentNexus never moves or overwrites your uncommitted changes | Commit or stash those files if you want the task isolated; otherwise it works in the project directory |
| `… integrated commit(s) are not applied to your branch yet, and this task would work in the shared project directory` | A shared-directory task would not see the integrated work | `agentnexus integrate --apply` first, or commit/stash so the task can use its own workspace |
| `workspace.mode is 'worktree' but …` | Worktrees were made mandatory and the repository cannot provide one | Fix the stated reason, or `agentnexus config set workspace.mode auto` |
| `check out your own working branch in the project directory first` | The main checkout is on an `agentnexus/*` branch or in detached-HEAD state | `git switch <your branch>` in the project directory |
| `your branch '…' and 'agentnexus/integration' have diverged and do not merge cleanly` | You changed the same lines that waiting integrated work changed | Inspect `git log <your branch>..agentnexus/integration`; apply or discard that work yourself, then retry |
| `… exists but is not a registered git worktree; move it away` | A leftover directory under `.agentnexus/worktrees/` | Move it elsewhere (check it for work you want to keep), then retry |
| `task finish` exits 7: "conflicts with work already integrated" | Another task that was integrated meanwhile touched the same lines | `agentnexus task attempt <ID> --note "merge conflict"`, let the implementing agent run `agentnexus task sync <ID>` and resolve the conflicts in its workspace, then `task finish` again |
| `task finish` exits 5: "passes alone but FAILS together with work integrated meanwhile; the merge was undone" | The pinned tests were re-run on the merged result and failed | Same as above: `task attempt`, `task sync`, fix, `task finish` |
| Tests fail in the workspace because dependencies are missing (`node_modules`, `.venv` …) | Untracked directories are not part of a worktree | List them in `.agentnexus/config.json`: `"workspace": {"link": ["node_modules"]}`; they are linked into every new workspace |
| Old worktrees pile up under `.agentnexus/worktrees/` | `workspace.cleanup` is `manual`, or git found uncommitted or untracked files in a workspace when its task completed and refused to remove it | `agentnexus workspace list`; `agentnexus workspace prune` removes the clean ones of completed tasks (branches are kept) |
| An agent wrote into the main checkout or another workspace with a shell command | Worktrees are isolation of work, not of access; the writer guard is a denylist | The scope gate rejects out-of-scope changes **inside the task branch**; files written elsewhere are not seen. For file-system confinement use Claude Code's sandbox (`agentnexus sandbox-settings`) |

## Tasks and gates

| Symptom | Cause | What to do |
|---|---|---|
| `task finish` / `task complete` exits 3 | A quality gate failed | The output lists each gate and the next step. Never edit the state files; fix the cause |
| `scope: changed outside the declared files: …` | The task branch's actual diff contains paths the task did not declare (also changes made with shell commands) | Have the agent revert them in the task workspace, or — if they belong to the task — `agentnexus task scope <ID> --add <path>` (conflict-checked), then finish again |
| `reproduction: bug fix without a recorded failing run of the same test command` | A `--kind fix` task (default for the debugger role) has no failing run before the passing one | Have the agent add a test that fails without the fix and run `agentnexus task verify <ID>` before fixing. If the bug cannot be reproduced by a test: `agentnexus task waive <ID> --reproduction --reason "…"` (shown as `[WARN]`; not available for critical tasks) |
| `task begin`: "tests PASS before the fix — a failing test must be added first" | The baseline run of a fix task passed | Same as above; the task packet tells the agent |
| `review: existing test file(s) were changed (…)` | The task modified or deleted an existing test file, so an independent review is mandatory whatever the priority | Give the review packet printed by `task finish` to `nexus-reviewer`, record its verdict with `agentnexus task review <ID> --reviewer nexus-reviewer --verdict …`, finish again |
| `tests: latest run … is not the configured test command` | The project pins `quality_gates.test_command` | Run `agentnexus task verify <ID>` without a command |
| `no test command is pinned and none was run for this task` | `task finish` has nothing to run | Pin one: `agentnexus config test-command -- <cmd>` (you, or `/nexus` after you confirm) |
| `tests: code was corrected after the last passing test run started` | A correction was recorded after the test run | Finish (or `task verify`) again |
| `… no longer count: they predate the last restart, correction or change request` | The task entered a new round (start after reopen/recover, `task attempt`, or a `changes-requested` review); earlier tests, reviews and approvals are void | Run the tests, the review and (for critical tasks) the approval again |
| `files in the task's scope changed after …; run it again` | The task's content changed after that test run / review / approval (in a workspace: the task commit has another git tree) | Repeat that step on the current content |
| `changes requested by reviewer; each of them must approve` | A reviewer's last verdict is `changes-requested` | That same reviewer has to approve the corrected work |
| `the passing run used … but the failing run used …` | No test command is pinned and the passing run used a different command | Run the same command, or pin one |
| `… is owned by session …; this session cannot change it` | The task was started by another Claude Code session | Work in that session, or `agentnexus task recover` if it was interrupted |
| `… is already being worked on by another agent instance in this round` | A task has one writing agent per round; a second agent tried to write for it | Let the first agent finish. A new round (`task attempt`, a `changes-requested` review, `task recover`) releases the claim |
| Guard: "this task works in its own workspace, not in the main project directory. Write to … instead" | The agent used a path in the main checkout | The message names the right path; the agent should retry there. Reads are redirected automatically |
| Guard: "… is not the workspace of a task that is active in this session" | An agent addressed another task's (or a finished task's) workspace | It should work only in the workspace named in its task packet |
| Guard: "outside the declared file scope" | An agent tried to write a file its task did not declare | `agentnexus task scope <ID> --add <path>`, then retry |
| Guard: "this agentnexus command belongs to the user" / "records the USER's own decision" | An agent tried a user-only command (`task approve`, `approval …`, `config set`, `config test-command`, `integrate --apply`, `state location`, `orchestrator use`, `install` …), or the main session tried `task approve`, `approval set-passphrase` or `state location` while a skill was active | Run it yourself in your own terminal if you want it |
| `… used its whole correction budget … must be decided by the user` | A task that hit the correction limit is being reopened | Run `agentnexus task reopen <ID> --reason …` yourself in a terminal; that grants a new budget |
| `a review can only be recorded while the task is active` | Review recorded before the task was started | Start the task first; review after the tests pass |
| `file scope … cannot be reduced to a directory` | `--files '*.md'`-style glob | List files or directories, or `.` for the whole project |
| `give the task ids this task depends on, or --clear` | `task depends <ID>` without arguments no longer clears dependencies | Pass the ids, or `--clear` |
| `approval: … is unverified` | The orchestrator's approval could not be matched to a Fable/Opus message in the Claude Code transcript (different machine, `--no-session-persistence`, transcript removed, or the command was issued by another agent) | `agentnexus task verify-approval <ID>` on the machine where the session ran, or approve it yourself: `agentnexus task approve <ID>` in your own terminal |
| `approval: … restricted fallback model` | The approving model was Sonnet/Haiku | Restore Fable/Opus (`agentnexus orchestrator restore`) and let it approve again, or `task approve` yourself |
| `enforcement: guard hooks were not observed …` | No guard hook **of an agent** ran in the task's session (project-scope install under `claude -p`, `agentnexus` not on PATH, or the work was done in the main session — a skill's session guard alone does not count) | Use the user-scope install or `claude --agents "$(agentnexus agents-json)"`; for a critical task approve it yourself with `agentnexus task approve <ID>` |
| `wrong approval passphrase` / `requires an approval passphrase` | A passphrase is set (or required by the project) | Enter it, or set one with `agentnexus approval set-passphrase` in your own terminal |
| `task approve` refuses to run | It only works in an interactive terminal outside Claude Code | Open a normal terminal in the project and run it there (not with `!` inside Claude Code) |
| `task begin` / `task start` exits 6 | Another running task declared overlapping files | It starts in a later batch; or narrow the scopes. `agentnexus task list --state running` |
| `task start`: "already running (session …)" | The task belongs to another session | `agentnexus task recover` shows whether it is interrupted (stale) or active elsewhere |
| Exit 4, task `failed` | Correction limit reached | Intended stop. Inspect `agentnexus task show <ID>`; `task reopen <ID> --reason …` after you changed something |
| Dependants are `blocked` | A dependency failed | They unblock automatically when it is reopened |

## Orchestrator and models

| Symptom | Cause | What to do |
|---|---|---|
| The orchestrator did not start / "Agent terminated early due to an API error" | Fable unavailable or its usage limit reached | `agentnexus orchestrator status` (shows recorded failures); `agentnexus orchestrator fallback` at a safe task boundary; `agentnexus orchestrator restore` later |
| "not switching: task(s) … are active" | Fallback is only applied at a safe task boundary | Let the tasks finish or `agentnexus task recover --apply`, then retry (`--force` only if you are sure) |
| Remaining quota shows "unknown" | Claude Code does not expose it to tools | Use `/usage` inside Claude Code; AgentNexus will not estimate it |
| Is Fable really being used? | Configured ≠ runtime | `agentnexus metrics summary` (runtime models from transcripts) or `agentnexus models check --live --model fable` (uses a little quota) |
| Describing work does not trigger AgentNexus | Skill selection is Claude's choice | Use `/nexus …`. The first use asks permission for the skill |
| The orchestrator's `agentnexus` commands run without a permission prompt | Its guard hook approves commands that consist only of allow-listed `agentnexus` calls | Intended. Nothing else is auto-approved; a command that also contains another program follows your normal permission settings |
| An orchestrator command is blocked: "… is not available to the orchestrator" | Its Bash is an allowlist (`agentnexus` orchestration commands, read-only git, a few read-only utilities) | Intended; it must delegate. `integrate --apply` and `task approve` are yours |
| Guard hooks do not seem active | Project-scope agents: hooks need the workspace trust dialog and never run in `claude -p` | Use a user-scope install, accept trust, or `claude --agents "$(agentnexus agents-json)"` |
| Hooks behave differently on Linux or Windows | Hook execution inside Claude Code has been verified on macOS only | Not verified; see [PLATFORMS.md](PLATFORMS.md). The enforcement gate reports when no agent guard ran |

## Metrics

| Symptom | Cause | What to do |
|---|---|---|
| `metrics summary`: "tokens unavailable", "runtime=unverified" | No transcript was imported for that agent | `/nexus` imports automatically; otherwise `agentnexus metrics import-session --session-id <id>` |
| Metrics missing after answering `/nexus` in a resumed session | Claude Code drops skill hooks on `/resume` | `agentnexus metrics import-session --session-id <id>` |
| An interrupted session's agents are missing | Unfinished subagents are skipped so partial numbers are not frozen | `agentnexus metrics import-session --session-id <id> --include-unfinished` (marked `partial`) |
| Nothing is imported for a session | Its working directory was outside this project (isolation) | Expected |

## Removing AgentNexus

```bash
agentnexus uninstall --dry-run     # see what would be removed
agentnexus uninstall               # removes unmodified managed files and the manifest
```

`uninstall` removes only the agents and skills. It never removes what belongs
to your projects: project memory (`.agentnexus/`), the task state under
`~/.agentnexus/projects/<id>/`, the `agentnexus/*` branches and their
worktrees. AgentNexus never deletes branches; `agentnexus workspace prune`
removes clean worktrees of completed tasks, the rest is yours to keep or
remove with git.

## Claude desktop app

| Symptom | Cause | What to do |
|---|---|---|
| `init` says "temporary scratch workspace … Nothing was created" | The conversation's working directory is one of the desktop app's scratch workspaces | Open a permanent folder in the app and run `/nexus` there, or keep the project where it is with `agentnexus init --allow-temporary` |
| `task approve` / `approval set-passphrase` answer "must be run by you in your own terminal" although you typed it yourself | The app's terminal panel and `!` commands run inside Claude | Open Terminal, iTerm or PowerShell and run the command there, with `--project-dir "<project path>"` |
| A critical task waits for approval although the orchestrator approved it | The approving command could not be found in the session transcript, or it was issued by a restricted fallback model | `agentnexus task verify-approval <ID>` shows what was found per record; if it stays unverified, approve it yourself as above |
| `/nexus` returns immediately saying the work is running | The app runs the orchestrator in the background | Wait for the completion message; `agentnexus brief` shows progress. Do not start the request again |
| Findings stay open on finished tasks | A finding of a completed task is closed only by a corrective task | Add the fix with `--fixes T-xxxx:F-n`, or `agentnexus task resolve T-xxxx F-n --by <completed task> --note "…"` |
