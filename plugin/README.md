# foreman plugin

The Claude Code side of the engine: skills (`/foreman:*`), agents and hooks. It holds no logic of its own; every
skill and hook calls the `foreman` CLI, which reads the active workspace.

0.1.2 has the coordinator hooks (SessionStart, PreCompact, Stop; see `docs/architecture.md`), the skills
`/foreman:plan`, `dispatch`, `land`, `rotate`, `garden` and `onboard`, and the agents `reviewer` and
`evidence-checker`. Worker hooks are not in this plugin: `foreman dispatch` writes them into each worker's settings,
so they cost nothing in other sessions.

Every plugin hook must exit 0 at once in a session that is not a foreman coordinator (its working directory is
inside a workspace), because a user-scope plugin's hooks run in every session; worker sessions
(`FOREMAN_ROLE=worker`) are skipped too.

Install from this checkout:

```
claude plugin marketplace add C:/git/foreman
claude plugin install foreman@foreman-local
```
