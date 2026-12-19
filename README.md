# foreman

Coordinate Claude Code worker sessions across many repos from a **workspace**: configuration (which repos, agent
profiles, permissions, gate tiers, shared resources) plus an on-disk task ledger. The coordinator session is
disposable, because everything it needs is rebuilt from disk; workers run in worktrees of each product repo under
permissions merged from the workspace, the repo and a profile.

The engine knows nothing about any project. Everything specific lives in a workspace.

- Why it is built this way: [docs/research.md](docs/research.md)
- How it fits together: [docs/architecture.md](docs/architecture.md)
- Every configuration key: [docs/config.md](docs/config.md)

## Install
Python 3.11+, git, Claude Code 2.1.234+.

```
python -m pip install -e C:/git/foreman
claude plugin marketplace add C:/git/foreman
claude plugin install foreman@foreman-local
```

## Start a workspace
```
foreman init C:/git/my-workspace --name my-workspace
cd C:/git/my-workspace
# add repos/<name>.toml for each repo (see repos/README.md), then:
foreman doctor
foreman lint
```

## Commands (0.1.0)
| Command | Does |
|---|---|
| `foreman init <path>` | create a workspace from the templates |
| `foreman doctor` | check Python, git, Claude Code, gh, the engine pin and every repo |
| `foreman lint` | validate config and the ledger: schemas, unknown repos and profiles, overlapping writes, caps, resources, leases |
| `foreman board [--check]` | regenerate `board/BOARD.md` (or test that it is current) |
| `foreman brief` | what a fresh coordinator needs: constraints, board, handoff, active plans |
| `foreman tier <repo> [base..head]` | the gate tier a change needs, the deciding paths and rules |
| `foreman explain <task>` | a worker's merged permissions and env, with the layer each came from (`--json`: the settings file) |
| `foreman task new <id> --repo R --title T` | a draft task from the template |

Coordinator hooks, dispatch, landing and the reconciler arrive in phases 2-4 ([architecture](docs/architecture.md#phases)).

## Develop
```
python -m pytest -q
claude plugin validate plugin
```
