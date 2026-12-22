---
name: land
description: Review and land a foreman worker's branch - mechanical checks, the tier's command run again, a clean-context review, PR per the repo's landing mode, then close it and tell sibling tasks. Use when a worker has finished (its session is done and its Report is written).
---
# Land a worker's branch

1. **Mechanical check**: `foreman land check <id>`. It fails on: no branch or no commits; paths changed outside
   `writes`; conflicts with the default branch; no Report from this round; files left uncommitted in the worktree. It
   warns when the change needs a higher tier than planned (or `full`, from an escalation path), when the Report names
   no command, and when the branch has moved since the Report. A scope breach is sent back, not waved through. It
   prints the path of the reviewer's packet.
2. **Verify**: `foreman land verify <id>` runs the tier's command in the worker's worktree and records the result. Run
   it in the background: it takes as long as the repo's checks do. Steps 2 and 3 can run at the same time.
   - Red: a NEEDS_WORK. Send the failing part of the log back as in step 3.
   - It cannot run on this machine (a service or tool is missing): say so to the owner. With their word,
     `foreman land open <id> --unverified "<why>"` opens the PR and writes the reason in it.
3. **Review**: run the `reviewer` agent with the packet's path and nothing else: not the diff, not the Report, not
   your opinion. Its first word is PASS or NEEDS_WORK. It lists everything it noticed; only `blocking` findings it
   holds likely make a NEEDS_WORK.
   - If it says it could not read the worktree, its verdict does not count: outside `auto` mode, reading there needs
     the owner's permission. Ask the owner to run `/add-dir <the worktree>`, then run the reviewer again.
   - Record it: `foreman land review <id> PASS` (or `NEEDS_WORK`). The task then shows which model and effort passed.
   - NEEDS_WORK: `foreman steer <id> "<the blocking findings>"` if the worker is still live. If it has ended, write
     them into the Brief and run `foreman dispatch <id> --again`: the next round starts from the task's branch, so its
     work carries over. Do not fix it yourself in the coordinator.
   - If you think a finding is wrong, check it in the code before you set it aside, and tell the owner you did.
   - PASS with findings: give them to the owner with the PR. Do not start another round for them.
4. **Mark it**: `foreman land check <id> --mark-review` (working → review). A new commit since step 2 makes the
   verification stale: run it again.
5. **Land** by the repo's landing mode (`references/modes.md`):
   - `pr` / `pr-owner-merges`: `foreman land open <id>` pushes the branch and opens the PR; never merge it. Tell
     the owner the PR, the tier, the review verdict and the findings left open.
   - `local-merge`: tell the owner the branch to merge, and the same; foreman does not merge.
6. **Once merged**: `foreman land done <id>`. It marks the task done and appends a note to every other in-flight
   task in the repo (`## Landed meanwhile`), telling live workers. They do not rebase: if a branch then
   conflicts, `land check` says so and the next round merges the default branch. Then `foreman commit`.
7. The repo's full tier runs after merge, per its `[full]` policy: `foreman full <repo> --due`, then
   `foreman full <repo>`. A red run bisects and raises a draft task. An escalated change runs it before merge:
   `foreman full <repo> --ref <branch>`.
