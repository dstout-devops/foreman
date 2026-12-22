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
Python 3.11+, git, Claude Code 2.1.354+.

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
foreman sync      # clone the repos this machine does not have yet
foreman doctor
foreman lint
```

## Commands (0.1.7)
| Command | Does |
|---|---|
| `foreman init <path>` | create a workspace from the templates |
| `foreman doctor` | check Python, git, Claude Code, gh, the engine pin and every repo |
| `foreman sync [repo ...]` | clone each missing repo from its `remote`, fetch the rest; never touches a working tree (`--no-fetch`) |
| `foreman lint` | validate config and the ledger: schemas, unknown repos and profiles, overlapping writes, caps, resources, leases |
| `foreman board [--check]` | regenerate `board/BOARD.md` (or test that it is current) |
| `foreman brief` | what a fresh coordinator needs: constraints, board, handoff, active plans |
| `foreman tier <repo> [base..head]` | the gate tier a change needs, the deciding paths and rules. It reads HEAD and the working tree in the checkout it is called from when that is one of the repo's worktrees (else the calling worker's worktree, else the main checkout); `--at <dir>` names one |
| `foreman explain <task>` | a worker's merged permissions and env, with the layer each came from (`--json`: the settings file) |
| `foreman task new <id> --repo R --title T` | a draft task from the template |
| `foreman task set <id> --status S` | change a task; transitions and required fields are checked (`--set k=v`, `--force`) |
| `foreman plan new\|done <slug>` | start an execution plan; move it to completed once its tasks are closed |
| `foreman decision new <slug>` | a decision record; `--supersedes` marks the old one superseded |
| `foreman commit -m M` | regenerate the board, refuse on lint errors, commit the workspace (`--check`: list uncommitted paths) |
| `foreman rotate` | commit a rewritten handoff so a fresh coordinator can take over |
| `foreman runners check [repo ...]` | each workflow job's `runs-on` against the repo's runner pools ([docs/runners.md](docs/runners.md)); reads only |
| `foreman runners build\|up\|down\|status\|prune` | on a machine that hosts: build images, start the runners the pools want, stop them, report, clean up leftovers |
| `foreman runners watch` | keep the pools filled: `up` every `[reconcile] interval_s` (`reconcile watch` does the same on a machine that hosts) |
| `foreman runners route <repo> local\|hosted` | point a pool's jobs at local runners or back at the hosted one, by a repository variable; changes it only with `--yes` |
| `foreman runners workflows <repo>` | prepare the `runs-on` change on branch `foreman/runners`; `--open` pushes it and opens a pull request (never merges) |
| `foreman garden` | report stale tasks, expired leases, orphan worktrees, finished plans; changes nothing |
| `foreman dispatch <id>` | claim a ready task and start a background worker in its own worktree (`--dry-run` shows the command and any refusal). `--again` continues a blocked, working or review task whose worker has ended: a new round on a new worktree and branch cut from the task's current branch; it refuses while the previous worker still runs |
| `foreman steer <id> "..."` / `foreman stop <id>` | tell a running worker something / stop it (it may only report) |
| `foreman reconcile tick\|watch` | bookkeeping against live sessions: leases, finished or stuck workers, shared failures, due full runs, board, commit (`--dispatch`, `--run-full` to act) |
| `foreman full <repo>` | run the full tier in its dedicated checkout; record it in `runs/`; a red run bisects and raises a task (`--due`, `--ref`, `--create`) |
| `foreman land check\|verify\|review\|open\|done <id>` | check a worker's branch (scope, tier, conflicts, Report); run its tier's command and record the result; record the reviewer's verdict; push and open its PR, which needs a green `verify`; close it once merged and tell sibling tasks |

Plugin (`/foreman:plan`, `dispatch`, `land`, `rotate`, `garden`, `onboard`; agent `reviewer`; coordinator hooks): in a session whose directory is inside a
workspace, the brief is injected at start, resume, `/clear` and after compaction; `/compact` is refused while the
workspace has uncommitted changes; each turn ends with the board regenerated and the ledger lint-clean. Outside a
workspace the hooks do nothing. The hooks run `python`, which must be the Python foreman is installed in.

Next: onboard the first workspace, then a measured pilot ([architecture](docs/architecture.md#phases)).

## Develop
```
python -m pytest -q
claude plugin validate plugin
```
