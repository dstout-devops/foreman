---
name: rotate
description: Hand off a foreman coordinator session and start fresh. Use at a milestone (a plan or batch landed, a phase closed), when the context is getting long, before stepping away, or when the PreCompact hook refuses compaction.
---
# Rotate the coordinator

A coordinator is disposable: everything the next one needs must be on disk. Rotating is cheap; losing state to a
compaction is not.

1. **Bring the ledger up to date.** Every task's status and fields match reality (`foreman task set ...`). Any
   decision made in this session that spans repos or will be asked again becomes a record:
   `foreman decision new <slug> --title "..." [--supersedes <older>]`. Plan progress, surprises and decision logs
   are written into the plan files.
2. **Rewrite `handoff/LATEST.md`** from `references/handoff.md`. Replace the file; do not append. It is read by a
   session that knows nothing of this one.
3. **Commit**: `foreman rotate -m "rotate: <one line>"` (add `--push` if the workspace has a remote). It refuses if
   the handoff was not rewritten, and if the ledger does not lint clean.
4. **Tell the owner** in two or three lines what was handed off, and that `/clear` (or a new session in the
   workspace) starts the next coordinator; the SessionStart hook injects the brief and this handoff.

Do not carry work across a rotation in your head. If something is not in a file, the next session will not know it.
