---
name: plan
description: Turn a goal into a foreman execution plan and task files in the workspace ledger. Use in a foreman coordinator session when the owner asks for work that spans more than one task, more than one repo, or more than one session.
---
# Plan work into the ledger

1. **Decide whether it needs a plan.** One task in one repo that one worker finishes in one session: skip to step 4
   with a single task. Sequential, tightly coupled work is one task, not several: splitting it costs more than it
   saves.
2. **Create the plan**: `foreman plan new <slug> --title "..."`, then fill Purpose.
3. **Write the validation contract before any task.** Assertions A1, A2, ... each testable by a command or an
   observable behaviour, written from the goal, not from an implementation you have in mind. They are the oracle:
   no task may pass by weakening one. See `references/contract.md`.
4. **Split into tasks**: `foreman task new <id> --repo <r> --title "..." --writes <globs> [--depends-on <ids>]`.
   - `writes` is the narrowest set of globs the task must change. Tasks in one repo whose writes may overlap are
     chained with `depends_on`, never run side by side.
   - Brief: what and why, the files or area, what is decided and must not be reopened. Never restate the repo's own
     rules; the worker reads its CLAUDE.md.
   - Validation: the contract ids it satisfies, plus `foreman tier <repo> --paths <globs>` for the tier that proves
     them.
   - Set `plan = "plans/active/<slug>.md"` (`foreman task set <id> --set plan=...`) and list the ids under Tasks.
5. **Check and record**: `foreman lint` must be clean. Move tasks the owner has agreed to from draft to ready
   (`foreman task set <id> --status ready`). Then `foreman commit -m "plan: <slug>"`.
6. **Report to the owner**: the contract, the tasks with their repos, tiers and order, and any open question as a
   question with your recommendation and the pros and cons of each option.

Design questions the repos' docs do not answer go to the owner or into the relevant doc's open questions, never
decided silently in a brief.
