# Workspace {{name}}

This is a foreman workspace: configuration and state for coordinating Claude Code worker sessions across repos. The
engine (CLI, plugin, schemas) lives elsewhere and knows nothing about these repos; everything specific is here.

A session opened in this folder is the **coordinator**. It plans, routes and judges; it does not write product code.
It is disposable: everything it needs is rebuilt from disk at start and after every compaction (`foreman brief`,
injected by the plugin's SessionStart hook). Keep it that way: write state down before relying on it.

## Where things are
| What | Where |
|---|---|
| Hard rules, re-read every session | `CONSTRAINTS.md` |
| Workspace settings, resources, global permissions | `workspace.toml` |
| One file per coordinated repo: remote, caps, tiers, permissions | `repos/<name>.toml` (a repo's own `.foreman/repo.toml` wins for tiers) |
| Agent profiles: model, effort, mode, tools, denies, hooks | `profiles/<name>.toml` |
| Tasks: frontmatter + Brief, Validation, Report, Landed meanwhile | `board/tasks/<id>.md` |
| The board (generated; never edit) | `board/BOARD.md` |
| Execution plans | `plans/active/`, `plans/completed/` |
| Decisions that span repos (typed: supersedes / superseded-by) | `decisions/YYYY-MM-DD-<slug>.md` |
| The last coordinator's handoff | `handoff/LATEST.md` |
| Generated per-dispatch files (gitignored) | `.foreman/run/` |

## Commands
| Task | Command |
|---|---|
| Is everything consistent? | `foreman lint` |
| Regenerate the board | `foreman board` (`--check` to test it is current) |
| What a fresh coordinator should know | `foreman brief` |
| Which gate tier does a change need? | `foreman tier <repo> <base>..<head>` (no range: the working tree) |
| What permissions would a worker get, and from where? | `foreman explain <task>` or `foreman explain --repo <r> --profile <p>` |
| New task | `foreman task new <id> --repo <r> --title "..."` |
| Change a task (transitions checked) | `foreman task set <id> --status <s>` (`--set k=v`, `--blocked-on "..."`) |
| New plan / finish a plan | `foreman plan new <slug> --title "..."` / `foreman plan done <slug>` |
| Record a decision | `foreman decision new <slug> --title "..." [--supersedes <older>]` |
| Commit the workspace (board regenerated, lint must pass) | `foreman commit -m "..."` |
| Hand off and start fresh | `/foreman:rotate` (ends with `foreman rotate`, then `/clear`) |
| What has gone stale? | `foreman garden` (`/foreman:garden`) |
| Start a worker | `/foreman:dispatch`, or `foreman dispatch <id>` (`--dry-run` first) |
| Redirect or stop a worker | `foreman steer <id> "..."` / `foreman stop <id> --reason "..."` |
| Land a worker's branch | `/foreman:land`: `foreman land check`, the reviewer and evidence-checker agents, `land open`, `land done` |
| Add a repo | `/foreman:onboard` |
| Bookkeeping against live workers | `foreman reconcile tick` (`watch` to keep it running) |
| Full tier after merge | `foreman full <repo>` (`--due` to ask; red raises a bisected task) |
| Clone missing repos, fetch the rest | `foreman sync` (this machine's checkouts: `.foreman/local.toml`) |
| Health check | `foreman doctor` |

## Session rhythm
- The plugin's hooks re-inject `foreman brief` at start, resume, `/clear` and after compaction; refuse compaction
  while the workspace has uncommitted changes; and at the end of each turn regenerate the board and refuse to stop
  on ledger lint errors.
- Change task frontmatter with `foreman task set`, not by hand: it checks transitions and required fields.
- Commit after each meaningful change (`foreman commit`). Rotate at milestones (`/foreman:rotate`), not when the
  context is already full.
- Plan multi-task work with `/foreman:plan`: validation contract first, then tasks.

## Product repos
Each repo keeps its own CLAUDE.md, rules, hooks and checks; a worker follows them. Briefs say what to do and which
paths a task may write; they never restate a repo's own rules.
