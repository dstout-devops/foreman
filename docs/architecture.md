# Architecture

## Three layers
| Layer | Holds | Knows about projects? |
|---|---|---|
| **Engine** (this repo) | the `foreman` CLI, JSON schemas, templates, the Claude Code plugin (skills, agents, hooks) | No. Nothing here names a repo, a language or a tool of any project. |
| **Workspace** (its own repo, one per portfolio) | `workspace.toml`, `repos/*.toml`, `profiles/*.toml`, the ledger (`board/`, `plans/`, `decisions/`, `handoff/`), `CONSTRAINTS.md` | Yes: all project knowledge is configuration here. |
| **Product repos** | their own code, CLAUDE.md, rules, hooks, checks; optionally `.foreman/repo.toml` | Unchanged by foreman, except the optional override file. |

A workspace pins an engine range (`engine = ">=0.2,<0.3"`); `foreman doctor` checks it.

## Roles
- **Coordinator**: a Claude Code session opened in the workspace. Plans, routes, judges, writes the ledger. Disposable:
  `foreman brief` (constraints, board, handoff, active plans) is injected at startup, resume and after compaction.
- **Worker**: a session in a product repo's worktree, started with a generated settings file (`--settings`) that
  sets `FOREMAN_ROLE=worker`, `FOREMAN_WORKSPACE`, `FOREMAN_TASK` and the merged permissions. Its whole brief is its
  task file. It writes only its task's Report.
- **Reconciler** (phase 4): a script, not a model. Polls tasks and `claude agents --json`, starts ready work within
  caps and resources, marks stalls and blocks, regenerates the board, commits the ledger. Never decides scope, never
  merges, never deletes.

## The ledger
One Markdown file per task: TOML frontmatter between `+++` lines, then `## Brief`, `## Validation`, `## Report`,
`## Landed meanwhile`. Statuses: draft → ready → claimed → working → review → landing → done, or blocked / dropped.

| Rule | Why |
|---|---|
| Frontmatter has one writer (coordinator or reconciler); a worker writes only its Report | one page per agent loses no facts; a shared table loses ~28% |
| In-flight tasks of one repo may not have overlapping `writes`, unless `depends_on` orders them | parallel writers on shared code break silently; overlap is checked conservatively; a chained pair lands in order, and lint warns while the later one runs early |
| `claimed` + `working` tasks count against `max_writers` and resources | review capacity and exclusive tools (one GUI editor per checkout) are the real limits |
| BOARD.md is generated and depends only on the ledger | `board --check` can be a hook; nobody hand-edits a view |

## Gates by tier
Per repo, ordered globs map each changed path to `lint`, `fast`, `seam` or `full`; `escalate` globs force `full`; an
unmapped path gets `tiers.unknown` (default `fast`) and a warning. A change takes the highest tier of its paths.
`full` is meant to run after merge, per batch or on a schedule (`[full]` in the repo file), with a bisect task on
red. `foreman tier` reports the tier, the deciding paths and the rule that decided each.

## Permissions
For one dispatch: engine baseline (`baseline.toml`) → workspace → repo → profile (with its `extends` chain). Every
rule keeps its source; deny wins over allow and ask from any layer. `*_commands` entries expand to both `Bash(...)`
and `PowerShell(...)` rules. `foreman explain` prints the merged result with sources, or the settings JSON a worker
would get.

## Plugin hooks
The plugin is installed at user scope, so its hooks run in every session. `plugin/hooks/run.py` imports
`foreman.hooks` (or the checkout's `src/` beside it) and exits 0 with no output unless the hook input's `cwd` is inside
a workspace; it never uses `CLAUDE_PROJECT_DIR`, which stays at the launch directory in worktree sessions. Workers
(`FOREMAN_ROLE=worker`) get no coordinator hooks.

| Event | Coordinator behaviour |
|---|---|
| SessionStart (startup, resume, clear, compact) | `additionalContext` = a one-line note on why, then `foreman brief`, capped at 9,500 characters |
| PreCompact (manual, auto) | on `/compact`, `decision: block` while the workspace has uncommitted paths (policy `rotation.block_precompact_when_dirty`); otherwise stdout steers the summary toward unrecorded decisions and the owner's words. An automatic compaction is never blocked (refused at the context limit, it fails the request): the summary is told which paths to commit |
| Stop | regenerates BOARD.md; blocks once (`stop_hook_active` lets the next stop through) on lint errors or transitions since HEAD that the table refuses |

A hook that raises exits 1 with the error on stderr: never a block, so a bug cannot wedge a session.

## Task transitions
`foreman task set` enforces: draft → ready | dropped; ready → claimed | draft | blocked | dropped; claimed → working
| ready | blocked | dropped; working → review | ready | blocked | dropped; review → landing | working | blocked |
dropped; landing → done | review | blocked; blocked → anything open; dropped → draft; done is terminal. Entering
claimed needs `writer` and `writes`, working also `branch`, review and landing `branch`, blocked `blocked_on`.
`--force` overrides. `foreman lint` and the Stop hook compare each task with its committed version and warn on a
move the table refuses (a hand edit).

## Repos
A repo is identified by its `remote`, which the workspace commits; where its checkout sits is decided per machine
(`.foreman/local.toml`, else `<repos_dir>/<name>`, by default under the gitignored `.foreman/repos/`). `foreman
sync` clones what is missing and fetches the rest, so a clone of the workspace is enough to start: nothing has to be
laid out by hand first. It only clones and fetches; a working tree is never changed. Workers still need a real
checkout, which is why a path always resolves; it is simply no longer part of what the workspace says about a repo.
A managed checkout is new to Claude Code, so `foreman doctor` will report it untrusted until the owner opens it once.

## Workers
`foreman dispatch <id>`:
1. Refuses unless the task is `ready` with `writes`, its dependencies are done, and claiming it keeps the repo's
   `max_writers`, its resources and the no-overlapping-writes rule.
2. Writes `.foreman/run/<id>/settings.json`: merged permissions, env (`FOREMAN_ROLE=worker`, workspace, repo,
   profile, task), and the profile's worker hooks.
3. Claims the task (`claimed`, writer `foreman-<id>`, lease, branch `worktree-<id>`, worktree path), commits, then
   runs `claude --bg --name foreman-<id> --worktree <id> --settings <file> --add-dir <workspace> --model <m> --effort <e> "<prompt>"` from the
   repo's main checkout, and records the session id (`working`).
   The task also records the model, effort and Claude Code version, and `land review` adds each verdict beside them. A launch failure puts the task back to `ready`.

Measured on Windows (Claude Code 2.1.334), and why it is built this way:
- A background session refuses an untrusted folder, and trust does not carry into a worktree folder made by hand.
  Started from the trusted main checkout with `--worktree`, Claude makes the worktree itself and the session runs.
- `--add-dir` also needs a trusted folder (the workspace is trusted when the owner opens a coordinator there).
  `foreman doctor` reports trust for the workspace and every repo; it never changes it.
- A `--worktree` session is isolated: it cannot edit files outside its worktree, `--add-dir` folders included. So a
  worker never edits its task file. It ends with its Report as its final message (after a line `REPORT`), and the
  worker Stop hook, a separate process outside that isolation, files it into the task's `## Report`.
- New worktrees branch from the remote default branch (`worktree.baseRef = "fresh"`, pinned in every worker's
  settings), or the main checkout's HEAD when there is no remote. Reusing a name overwrites `worktree-<name>`
  without checking for unmerged commits, so dispatch refuses when that branch exists. `baseRef` takes no branch
  name, so a task with a `base` gets a WorktreeCreate hook in its settings that runs `git worktree add -b
  worktree-<id>` from that ref (a subagent's worktree, from the HEAD it was asked from); git removes them as usual.
- `env` from `--settings` reaches the session's tools. Hooks get the workspace and task as arguments instead, so
  nothing depends on hook environments.

Worker hooks live in the worker's settings, not the plugin, so other sessions never pay for a PreToolUse hook. The
PreToolUse guard refuses the call when it cannot check it: it exits 2 on an error of its own, and `onFailure: "block"`
covers a Python that does not start or a timeout. It reads only the run directory and, for edits, the task file, so a
broken `workspace.toml` does not stop running workers. The other hooks let the session go on when they fail.

| Hook | Event | Does |
|---|---|---|
| write-scope | PreToolUse (Edit, Write, MultiEdit, NotebookEdit) | refuses paths outside the worktree or the task's `writes`; always refuses the task file |
| kill-switch | PreToolUse (every tool) | after `foreman stop`, refuses every tool: the worker reports and ends |
| steer | PostToolUse, Stop | delivers `foreman steer` text once: as context after the next tool call, or when the worker tries to end |
| report-check | Stop | files the final message's Report; blocks once if there is none or it names no command in backticks. A worker paused on its own background tasks is let go without one; a Report once filed is replaced only by a newer Report |

The Stop hook also writes `.foreman/run/<id>/report.json`: whether this round filed a Report, the commit it was filed
at, and what background work the worker is waiting for. The reconciler and `land check` read that record rather than
the wording of the Report. `dispatch` removes it at the start of a round; without one, a first round's Report section
is taken at its word.

Shell commands can still write anywhere in the worktree; `land check` catches that afterwards (paths changed
outside `writes` fail it).

`foreman land check <id>`: the branch exists and has commits; every changed path is in `writes`; the change's tier
(a higher one than planned, or `full` from an escalation path, warns); no conflict with the default branch (`git
merge-tree`); the Report is this round's, names a command, and was filed at the branch's last commit (else it warns); nothing in the worktree is left uncommitted. It writes the reviewer's packet (`.foreman/run/<id>/review.md` and
`review.diff`), so the reviewer needs no shell and cannot write or push.

`foreman land verify <id>` runs the tier's command in the worker's worktree (the planned tier's, if that is higher) and
records the commit, command, exit code and duration on the task, with the output in `.foreman/run/<id>/verify.log`.
It records nothing if the branch moves or the check leaves files behind. A Report says what a worker ran; this shows
it. `land open` refuses without a green one for the branch's last commit and the tier's current command;
`--unverified "<why>"` opens the PR all the same and writes the reason in it. On Windows, `verify` and `foreman full`
run commands in Git Bash, as workers do; without it, in `cmd.exe`.

`land open` pushes and opens a PR (modes `pr`,
`pr-owner-merges`); `local-merge` repos are merged by the owner. `land done` needs the PR merged (or the branch an
ancestor of the default branch), marks the task done, appends a line to `## Landed meanwhile` of every other
in-flight task in the repo, and steers their live workers.

## The reconciler
`foreman reconcile tick` reads the ledger and `claude agents --json --all` and does only bookkeeping:

| Worker session | Task becomes |
|---|---|
| running (`status` busy, `state` working) | lease renewed once under half is left; `working` again if the reconciler had blocked it |
| running longer than its profile's `max_hours` | stopped as by `foreman stop`: it ends with its Report |
| `state` done, or waiting for an answer, with this round's Report filed | `review` (land it; the Report holds the questions) |
| `state` done, no Report, its own background work still running | unchanged until the lease runs out |
| `state` done, no Report | `blocked` (`worker: ... ended without a Report`) |
| `state` blocked (waiting for input or a permission), no Report | `blocked` (`worker: ... claude attach <name>`; with the `[sdk]` extra, its last words) |
| failed, stopped | `blocked` |
| gone, lease expired | `blocked`; a claim that never launched goes back to `ready` |

Blocks the reconciler sets start `worker:`; it never clears an owner's or coordinator's block. Three tasks (or
`[reconcile] shared_failure_min`) whose Reports share an error line, after paths and numbers are normalised, raise
one draft `shared-failure-<hash>` task. With `--dispatch` (or `auto_dispatch`) it starts ready tasks that pass every
dispatch check; with `--run-full` (or `run_full`) it runs due full tiers; otherwise it says what is due. Then it
regenerates the board and commits the ledger. `watch` ticks every `interval_s` until Ctrl-C or
`.foreman/run/RECONCILE_STOP` exists; run it in a terminal, or a tick from the OS scheduler.

## The full tier
`foreman full <repo>` checks out the default branch (from origin when there is a remote) in the repo's `[full]
checkout`, a clean checkout of foreman's own (`--create` adds it as a worktree), runs `[full] command`, and writes
`runs/<repo>.toml` (last run and last green, committed with the ledger) and a log under `.foreman/run/full/`. It is
due after `every_merges` first-parent commits or `max_age_h` with new commits. A red run bisects last-green..red
with `git bisect run` in that checkout and raises a draft `full-red-<repo>-<sha>` task naming the first bad commit.
`--ref <branch>` runs it on a branch before merge (for escalated changes) without touching `runs/`.

## Phases
1. Engine skeleton: CLI (`init`, `doctor`, `lint`, `board`, `brief`, `tier`, `explain`, `task new`), schemas,
   templates, plugin manifest, tests. **Done in 0.1.0.**
2. Coordinator loop: SessionStart / PreCompact / Stop hooks; `/foreman:plan`, `/foreman:rotate`, `/foreman:garden`;
   `task set` (checked transitions), `plan`, `decision`, `commit`, `rotate`, `garden`. **Done in 0.1.1.**
3. Workers: `dispatch` (checks, settings, claim, lease, background launch), worker hooks (write-scope, steer,
   kill-switch, report-check), `steer`, `stop`, `land check|open|done`, `/foreman:dispatch`, `/foreman:land`,
   `/foreman:onboard`, the reviewer and evidence-checker agents (the latter until 0.2.1), trust checks in `doctor`. **Done in 0.1.2.**
4. Reconciler and full runner: `reconcile tick|watch`, `full <repo>` (record, bisect, red task), `runs/` in the
   ledger. **Done in 0.1.3.**
5. Onboard the first workspace. Repos by remote, `sync`, `.foreman/local.toml`: **0.1.5.**
6. Pilot, measured.
7. Self-hosted Actions runners per repo, on a machine that volunteers ([runners.md](runners.md)). Configuration,
   its checks in `lint` and `doctor`, and `runners check`: **0.1.8.** `runners build`, `up`, `down`, `status`,
   `prune` over `wslc` or Docker: **0.1.10.** `runners watch` and the same pass in `reconcile watch`, `route`,
   `workflows`: **0.1.11.**
