# Architecture

## Three layers
| Layer | Holds | Knows about projects? |
|---|---|---|
| **Engine** (this repo) | the `foreman` CLI, JSON schemas, templates, the Claude Code plugin (skills, agents, hooks) | No. Nothing here names a repo, a language or a tool of any project. |
| **Workspace** (its own repo, one per portfolio) | `workspace.toml`, `repos/*.toml`, `profiles/*.toml`, the ledger (`board/`, `plans/`, `decisions/`, `handoff/`), `CONSTRAINTS.md` | Yes: all project knowledge is configuration here. |
| **Product repos** | their own code, CLAUDE.md, rules, hooks, checks; optionally `.foreman/repo.toml` | Unchanged by foreman, except the optional override file. |

A workspace pins an engine range (`engine = ">=0.1,<0.2"`); `foreman doctor` checks it.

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
| In-flight tasks of one repo may not have overlapping `writes` | parallel writers on shared code break silently; overlap is checked conservatively |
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
| PreCompact (manual, auto) | `decision: block` while the workspace has uncommitted paths (policy `rotation.block_precompact_when_dirty`); otherwise stdout steers the summary toward unrecorded decisions and the owner's words |
| Stop | regenerates BOARD.md; blocks once (`stop_hook_active` lets the next stop through) on lint errors or transitions since HEAD that the table refuses |

A hook that raises exits 1 with the error on stderr: never a block, so a bug cannot wedge a session.

## Task transitions
`foreman task set` enforces: draft → ready | dropped; ready → claimed | draft | blocked | dropped; claimed → working
| ready | blocked | dropped; working → review | ready | blocked | dropped; review → landing | working | blocked |
dropped; landing → done | review | blocked; blocked → anything open; dropped → draft; done is terminal. Entering
claimed needs `writer` and `writes`, working also `branch`, review and landing `branch`, blocked `blocked_on`.
`--force` overrides. `foreman lint` and the Stop hook compare each task with its committed version and warn on a
move the table refuses (a hand edit).

## Phases
1. Engine skeleton: CLI (`init`, `doctor`, `lint`, `board`, `brief`, `tier`, `explain`, `task new`), schemas,
   templates, plugin manifest, tests. **Done in 0.1.0.**
2. Coordinator loop: SessionStart / PreCompact / Stop hooks; `/foreman:plan`, `/foreman:rotate`, `/foreman:garden`;
   `task set` (checked transitions), `plan`, `decision`, `commit`, `rotate`, `garden`. **Done in 0.1.1.**
3. Workers: dispatch (settings rendering, claim, lease), worker hooks (write-scope, steer, kill-switch,
   report-check), `/foreman:dispatch`, `/foreman:land`, `/foreman:onboard`, reviewer and evidence-checker agents.
4. Reconciler and full runner.
5. Onboard the first workspace.
6. Pilot, measured.
