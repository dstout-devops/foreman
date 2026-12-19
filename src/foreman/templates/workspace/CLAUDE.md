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
| One file per coordinated repo: path, caps, tiers, permissions | `repos/<name>.toml` (a repo's own `.foreman/repo.toml` wins for tiers) |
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
| Health check | `foreman doctor` |

## Product repos
Each repo keeps its own CLAUDE.md, rules, hooks and checks; a worker follows them. Briefs say what to do and which
paths a task may write; they never restate a repo's own rules.
