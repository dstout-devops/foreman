---
name: garden
description: Tend a foreman workspace - stale tasks, expired leases, orphan worktrees, finished plans, old handoffs, uncommitted state. Use at the start of a coordinator session, weekly, or when the board looks wrong.
---
# Garden the workspace

1. Run `foreman garden` (it changes nothing). Each item has a kind, a place, what is wrong, and a suggested action.
2. Fix what is plainly bookkeeping yourself: statuses that no longer match reality (`foreman task set`), plans
   whose tasks are all done (write the retrospective, then `foreman plan done <slug>`), lint errors.
3. **Ask the owner before anything that removes or discards**: worktrees, branches, dropped work, a task set back
   from working. List them in one message with what each holds (unmerged commits? uncommitted changes? which
   task?) and your recommendation for each. Removing merged branches and their worktrees can use the
   `commit-commands` plugin's `/clean_gone` once the owner says yes.
4. **Check that every agent still earns its context**: a profile, hook or skill that no task has used, or a rule
   the model now follows unprompted, is a candidate to delete. Raise it with the owner; harnesses should shrink as
   models improve.
5. `foreman commit -m "garden: <what changed>"`.
