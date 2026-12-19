# Handoff template

Write `handoff/LATEST.md` with these sections, each short. A fresh coordinator reads it right after CONSTRAINTS.md
and the board, so do not repeat the board; say what the board cannot.

```markdown
# Handoff <YYYY-MM-DD HH:MM UTC>

## In flight
For each task in claimed/working/review/landing: one line on where it actually is (beyond its status), and what the
next session must do about it.

## Waiting on the owner
Each question or approval, as asked, with my recommendation. Note what the owner already approved and its scope
(an approval covers only what it covered).

## Next moves
The next two or three things to do, in order, and why that order.

## Do not rediscover
Facts learned the hard way this session that are not yet in a repo's docs: a tool quirk, a failed approach and why
it failed, a constraint discovered. Link the file or commit that holds the detail.
```
