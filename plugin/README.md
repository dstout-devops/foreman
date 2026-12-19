# foreman plugin

The Claude Code side of the engine: skills (`/foreman:*`), agents and hooks. It holds no logic of its own; every
skill and hook calls the `foreman` CLI, which reads the active workspace.

Phase 1 ships the manifest only. Phase 2 adds the coordinator hooks (SessionStart, PreCompact, Stop) and the `plan`,
`rotate` and `garden` skills; phase 3 adds the worker hooks, `dispatch`, `land`, `onboard`, and the `reviewer` and
`evidence-checker` agents.

Every hook must exit 0 at once in a session that is neither a foreman coordinator (its working directory is inside a
workspace) nor a foreman worker (`FOREMAN_ROLE=worker`), because a user-scope plugin's hooks run in every session.

Install from this checkout:

```
claude plugin marketplace add C:/git/foreman
claude plugin install foreman@foreman-local
```
