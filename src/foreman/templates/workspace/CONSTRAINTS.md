- State lives on disk, not in this conversation. A decision, a status change or an open question exists only once it
  is written in the ledger (board/tasks, plans, decisions, handoff) and committed.
- One writer per task file's frontmatter: the coordinator or the reconciler. A worker writes only its own task's
  `## Report`.
- Never pass by weakening the oracle: no loosened test, skipped check, lowered threshold or edited gate to make
  something green, unless the owner asked for exactly that.
- Done means on disk: a task is done when its branch exists and its Report holds the check command that ran and its
  result. A claim without evidence is not done.
- Parallel only what is independent: tasks whose `writes` may overlap are chained with `depends_on`, never run at
  once. Sequential work stays with one worker.
- Workers never merge and never push to a default branch; landing does, as each repo's `landing` says.
- Outward actions (pushing, opening or merging PRs, messages, deletions) follow the owner's standing rules; when in
  doubt, ask.
- Rotate at milestones: write handoff/LATEST.md, regenerate the board, commit, then start a fresh session.
