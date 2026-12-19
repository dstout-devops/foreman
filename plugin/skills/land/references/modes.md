# Landing modes

| Mode | Who merges | foreman does |
|---|---|---|
| `pr` | the repo's own rules (CI, auto-merge if the owner set it) | push, open PR |
| `pr-owner-merges` | the owner, by hand | push, open PR, report it |
| `local-merge` | the owner, locally (repos with no remote) | name the branch; nothing else |

foreman never merges, never force-pushes and never deletes a branch: the engine baseline denies those to workers,
and the coordinator follows the same rule. After a merge, `foreman garden` lists the worktree and branch for the
owner to remove (the `commit-commands` plugin's `/clean_gone` does it after a yes).

Why telling siblings matters: informing in-flight agents of a concurrent change that landed recovered 82% of the
interference between them (arXiv 2609.25396).
