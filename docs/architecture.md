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

## Plugin hooks (phase 2-3)
The plugin is installed at user scope, so its hooks run in every session. Each exits 0 at once unless the session is
a coordinator (its `cwd` is inside a workspace) or a worker (`FOREMAN_ROLE=worker`). Hooks read the hook input's
`cwd`, never `CLAUDE_PROJECT_DIR`, which stays at the launch directory in worktree sessions.

## Phases
1. Engine skeleton: CLI (`init`, `doctor`, `lint`, `board`, `brief`, `tier`, `explain`, `task new`), schemas,
   templates, plugin manifest, tests. **Done in 0.1.0.**
2. Coordinator loop: SessionStart / PreCompact / Stop hooks; `/foreman:plan`, `/foreman:rotate`, `/foreman:garden`.
3. Workers: dispatch (settings rendering, claim, lease), worker hooks (write-scope, steer, kill-switch,
   report-check), `/foreman:dispatch`, `/foreman:land`, `/foreman:onboard`, reviewer and evidence-checker agents.
4. Reconciler and full runner.
5. Onboard the first workspace.
6. Pilot, measured.
