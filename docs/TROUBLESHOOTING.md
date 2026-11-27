# Troubleshooting

Start with `agentnexus doctor` (add `--json` for a machine-readable report) and
`agentnexus status`. Neither writes anything.

## Installation

| Symptom | Cause | What to do |
|---|---|---|
| `/nexus` says the `agentnexus` tool is not on PATH | Claude Code's shell cannot find the CLI | Install with `pipx install <path-to-checkout>` (not on PyPI yet), restart Claude Code, check `agentnexus doctor` → `agentnexus-cli` |
| `install` exits 2 and lists `conflict` | A file with a `nexus-…` name already exists and was not created by AgentNexus | It is never overwritten. Rename or remove your file, then re-run `install` |
| `doctor`: `user-modified[...]` | You edited an installed file | Intentional: AgentNexus keeps your edit and stops updating that file. Delete it and re-run `install` to get the shipped version back |
| `doctor`: `upgrade[...]` | Installed files are from an older AgentNexus | Run `agentnexus install` |
| Install was interrupted (crash, Ctrl-C) | — | Run `agentnexus install` again; it resumes without conflicts |
| Installed in both user and project scope | Both exist | In that project the project copy wins; `status` marks the effective one. Remove one with `uninstall --scope …` if unintended |
| `status` shows nothing installed | Different config dir | Check `$CLAUDE_CONFIG_DIR`; `--scope project` installs live in `<project>/.claude` |

## Tasks and gates

| Symptom | Cause | What to do |
|---|---|---|
| `task complete` exits 3 | A quality gate failed | The output lists each gate. Never edit `tasks.json`; fix the cause |
| `tests: latest run … is not the configured test command` | The project pins `quality_gates.test_command` | Run `agentnexus task verify <ID>` without a command |
| `tests: code was corrected after the last passing test run started` | A correction was recorded after the test run | Run `task verify` again |
| `… no longer count: they predate the last restart, correction or change request` | The task entered a new round (start after reopen/recover, `task attempt`, or a `changes-requested` review); earlier tests, reviews and approvals are void | Run the tests, the review and (for critical tasks) the approval again |
| `files in the task's scope changed after …; run it again` | A declared file changed after that test run / review / approval | Repeat that step on the current code |
| `changes requested by reviewer; each of them must approve` | A reviewer's last verdict is `changes-requested` | That same reviewer has to approve the corrected work |
| `the passing run used … but the failing run used …` | No test command is pinned and the passing run used a different command | Run the same command, or pin one: `agentnexus config test-command -- <cmd>` |
| `… is owned by session …; this session cannot change it` | The task was started by another Claude Code session | Work in that session, or `agentnexus task recover` if it was interrupted |
| `… used its whole correction budget … must be decided by the user` | A task that hit the correction limit is being reopened | Run `agentnexus task reopen <ID> --reason …` yourself in a terminal; that grants a new budget |
| `a review can only be recorded while the task is active` | Review recorded before `task start` | Start the task first; review after the tests pass |
| `file scope … cannot be reduced to a directory` | `--files '*.md'`-style glob | List files or directories, or `.` for the whole project |
| `approval: … is unverified` | The orchestrator's approval could not be matched to a Fable/Opus message in the Claude Code transcript (different machine, `--no-session-persistence`, transcript removed, or the command was issued by another agent) | `agentnexus task verify-approval <ID>` on the machine where the session ran, or approve it yourself: `agentnexus task approve <ID>` in your own terminal |
| `approval: … restricted fallback model` | The approving model was Sonnet/Haiku | Restore Fable/Opus (`agentnexus orchestrator restore`) and let it approve again, or `task approve` yourself |
| `enforcement: guard hooks were not observed …` | No AgentNexus guard hook ran in the task's session (project-scope install under `claude -p`, `agentnexus` not on PATH, or the work was not done by a guarded agent) | Use the user-scope install or `claude --agents "$(agentnexus agents-json)"`; for a critical task approve it yourself with `agentnexus task approve <ID>` |
| `wrong approval passphrase` / `requires an approval passphrase` | A passphrase is set (or required by the project) | Enter it, or set one with `agentnexus approval set-passphrase` in your own terminal |
| `task approve` refuses to run | It only works in an interactive terminal outside Claude Code | Open a normal terminal in the project and run it there (not with `!` inside Claude Code) |
| `task start` exits 6 | Another running task declared overlapping files | Wait for it, or narrow the scopes. `agentnexus task list --state running` |
| `task start`: "already running (session …)" | The task belongs to another session | `agentnexus task recover` shows whether it is interrupted (stale) or active elsewhere |
| Exit 4, task `failed` | Correction limit reached | Intended stop. Inspect `agentnexus task show <ID>`; `task reopen <ID> --reason …` after you changed something |
| Dependants are `blocked` | A dependency failed | They unblock automatically when it is reopened |
| A guard message "outside the declared file scope" | An agent tried to write a file its task did not declare | `agentnexus task scope <ID> --add <path>` (conflict-checked), then retry |
| `tasks.json: …` error in `doctor` | The file was edited by hand or is corrupt | Restore it from version control or a backup; AgentNexus will not guess |
| "timed out waiting for …tasks.lock" | Another `agentnexus` process holds the lock | Usually transient. If a process is stuck, end it; the OS releases the lock |

## Orchestrator and models

| Symptom | Cause | What to do |
|---|---|---|
| The orchestrator did not start / "Agent terminated early due to an API error" | Fable unavailable or its usage limit reached | `agentnexus orchestrator status` (shows recorded failures); `agentnexus orchestrator fallback` at a safe task boundary; `agentnexus orchestrator restore` later |
| "not switching: task(s) … are active" | Fallback is only applied at a safe task boundary | Let the tasks finish or `agentnexus task recover --apply`, then retry (`--force` only if you are sure) |
| Remaining quota shows "unknown" | Claude Code does not expose it to tools | Use `/usage` inside Claude Code; AgentNexus will not estimate it |
| Is Fable really being used? | Configured ≠ runtime | `agentnexus metrics summary` (runtime models from transcripts) or `agentnexus models check --live --model fable` (uses a little quota) |
| Describing work does not trigger AgentNexus | Skill selection is Claude's choice | Use `/nexus …`. The first use asks permission for the skill |
| Guard hooks do not seem active | Project-scope agents: hooks need the workspace trust dialog and never run in `claude -p` | Use a user-scope install, accept trust, or `claude --agents "$(agentnexus agents-json)"` |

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

Project memory (`.agentnexus/`) is yours and is never removed by `uninstall`.
