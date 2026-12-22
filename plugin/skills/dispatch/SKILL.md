---
name: dispatch
description: Start ready foreman tasks in background worker sessions, each in its own worktree. Use in a foreman coordinator session when the owner wants work started, after /foreman:plan.
---
# Dispatch workers

1. **Pick tasks**: `ready`, dependencies done, within each repo's `max_writers` and the workspace's resources.
   `foreman lint` and the board show the room. Prefer fewer writers you can review over more you cannot: review is
   the bottleneck. Tightly sequential work stays one task.
   A small change whose Brief leaves nothing to decide may name the cheaper `worker-small` in its `profile`.
2. **Dry run each**: `foreman dispatch <id> --dry-run`. It shows the profile, its model and effort, the worker's session name, branch,
   worktree, lease, the exact `claude` command and anything that refuses it (status, missing `writes`, overlapping
   writes with an in-flight task, a cap or a resource). Fix the ledger rather than force past it.
3. **Dispatch**: `foreman dispatch <id>`. It claims the task, commits the ledger, starts
   `claude --bg --worktree <id>` from the repo's main checkout with generated settings
   (`.foreman/run/<id>/settings.json`: merged permissions, env, and the worker hooks), and records the session.
   - Refused with "not trusted": the owner must open `claude` once in that folder and accept the trust prompt.
     Do not try to work around trust.
4. **Circuit breaker**: start a batch two or three at a time. If two of the first three fail the same way (build
   broken, a tool missing, the same error), stop the batch, raise one task for the shared cause, and tell the owner.
5. **While they run**: `foreman reconcile tick` keeps the ledger in step with the sessions (leases, finished,
   waiting for input, gone); `claude logs foreman-<id>` shows one. Redirect one with
   `foreman steer <id> "..."`; stop one with `foreman stop <id> --reason "..."` (it may then only write its Report).
   Never edit a worker's worktree yourself.
6. When a worker ends, land it with /foreman:land.

The worker hooks hold the line inside the session: edits outside `writes` and to the task file outside its Report
are refused; a steer arrives after the next tool call, or when the worker tries to end; the worker cannot stop
without a Report that names its evidence, unless it is waiting for its own background work.
