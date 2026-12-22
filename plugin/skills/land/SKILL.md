---
name: land
description: Review and land a foreman worker's branch - mechanical checks, a clean-context review, evidence check, PR per the repo's landing mode, then close it and tell sibling tasks. Use when a worker has finished (its session is done and its Report is written).
---
# Land a worker's branch

1. **Mechanical check**: `foreman land check <id>`. It fails on: no branch or no commits; paths changed outside
   `writes`; conflicts with the default branch; no Report from this round; files left uncommitted in the worktree. It warns when the change needs a higher tier than
   planned (or `full`, from an escalation path) when the Report names no command, and when the branch has moved since the Report. A scope breach is sent back,
   not waved through.
2. **Evidence**: run the `evidence-checker` agent with the task file and the branch. It answers whether the
   Report's checks are real (the commands exist for this tier, the results are plausible, nothing was weakened). If
   in doubt, run the tier command yourself in the worktree: `foreman tier <repo> <base>...<branch>` prints it.
3. **Review**: run the `reviewer` agent on the diff (`git diff <base>...<branch>` in the repo) with only the task's
   Validation and Brief, not this conversation. Its first word is PASS or NEEDS_WORK.
   - Record it: `foreman land review <id> PASS` (or `NEEDS_WORK`). The task then shows which model and effort passed.
   - NEEDS_WORK: `foreman steer <id> "<the findings>"` if the worker is still live. If it has ended, write the
     findings into the Brief and run `foreman dispatch <id> --again`: the next round starts from the task's branch, so
     its work carries over. Do not fix it yourself in the coordinator.
4. **Mark it**: `foreman land check <id> --mark-review` (working → review).
5. **Land** by the repo's landing mode (`references/modes.md`):
   - `pr` / `pr-owner-merges`: `foreman land open <id>` pushes the branch and opens the PR; never merge it. Tell
     the owner the PR, the tier, and the review verdict.
   - `local-merge`: tell the owner the branch to merge; foreman does not merge.
6. **Once merged**: `foreman land done <id>`. It marks the task done and appends a note to every other in-flight
   task in the repo (`## Landed meanwhile`), telling live workers. They do not rebase: if a branch then
   conflicts, `land check` says so and the next round merges the default branch. Then `foreman commit`.
7. The repo's full tier runs after merge, per its `[full]` policy: `foreman full <repo> --due`, then
   `foreman full <repo>`. A red run bisects and raises a draft task. An escalated change runs it before merge:
   `foreman full <repo> --ref <branch>`.
