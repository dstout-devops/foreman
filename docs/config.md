# Configuration reference

All files are TOML, validated by `foreman lint` against `src/foreman/schemas/*.json`. Unknown keys are errors, so a
typo never silently does nothing. Paths in TOML may use forward slashes on Windows (`"C:/git/app"`).

## workspace.toml
| Key | Type | Default | Meaning |
|---|---|---|---|
| `name` | string, `^[a-z0-9][a-z0-9-]*$` | required | the workspace's name |
| `engine` | version range | required | engine versions this workspace works with, e.g. `">=0.2,<0.3"` (`>=`, `>`, `<=`, `<`, `==`) |
| `description` | string | | |
| `repos_dir` | string | `.foreman/repos` | where a repo with a `remote` and no `path` is checked out, as `<repos_dir>/<name>`; `.foreman/local.toml` can replace it for one machine |
| `default_profile` | string | `worker-default` | profile for repos that name none; must exist in `profiles/` |
| `warn_total_writers` | int ≥1 | 4 | the board and lint warn above this many writing tasks across all repos |
| `landing` | `pr` \| `pr-owner-merges` \| `local-merge` | | default landing mode for repos |
| `[ledger]` | table | see below | where the ledger lives, relative to the workspace root |
| `[rotation]` | `block_precompact_when_dirty` (bool, default true) | | the PreCompact hook refuses `/compact` (never an automatic compaction) while the workspace has uncommitted paths |
| `[full_runs]` | `every_merges`, `max_age_h` (int) | | default trigger for a repo's full tier after merge |
| `[brief]` | `max_chars` (int ≥500) | 8000 | cap on `foreman brief` |
| `[resources.<name>]` | `capacity` (int ≥1), `description` | | an exclusive resource: at most `capacity` writing tasks may use it |
| `[permissions]` | see Permissions | | added to every worker |
| `[reconcile]` | `auto_dispatch` (bool, false), `run_full` (bool, false), `interval_s` (int ≥10, 60), `shared_failure_min` (int ≥2, 3) | | what `reconcile tick` may start on its own, how often `watch` ticks, when a repeated error raises a task |
| `[runner_envs.<name>]` | table; `<name>` matches `^[a-z0-9][a-z0-9-]*$` | | a runner environment: see Runners |
| `[runners]` | `name_prefix` (string, `fm-<workspace name>`), `image_max_age_d` (int ≥1, 30) | | how runners are named (`<prefix>-<env>-<machine>-<random>`, at most 64 characters); how old an environment's image may be before `doctor` warns |
| `[dispatch]` | `lease_hours` (int, 8), `add_workspace_dir` (bool, true), `plugin_dir`, `claude` (strings) | | worker launch: lease length; give workers the workspace with `--add-dir`; a `--plugin-dir` for workers; the `claude` executable |

`[ledger]` keys and defaults: `tasks = "board/tasks"`, `board = "board/BOARD.md"`, `plans = "plans"`,
`decisions = "decisions"`, `handoff = "handoff/LATEST.md"`, `constraints = "CONSTRAINTS.md"`, `runs = "runs"` (full-tier results).

## repos/&lt;name&gt;.toml
The file name is the repo's name in tasks.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `remote` | string | required unless `path` is set | the repo's identity: the URL `foreman sync` clones it from. Commit this, not a path |
| `path` | string | `<repos_dir>/<name>` | the repo's main checkout, when it must be the same on every machine; otherwise leave it out and let each machine decide (below) |
| `local_only` | bool | false | no remote: never push, never clone; needs `path` |
| `default_branch` | string | `main` | |
| `max_writers` | int ≥0 | 1 | writing tasks (`claimed`, `working`) allowed at once; 0 pauses the repo |
| `profile` | string | workspace `default_profile` | the worker profile for this repo |
| `landing` | landing mode | workspace `landing` | |
| `uses_resources` | array of `{ resource, globs }` | | a task whose `writes` may overlap `globs` uses `resource` |
| `[tiers]` | see Tiers | | |
| `escalate` | globs | | any changed path matching one forces `full` before merge |
| `[full]` | `command`, `checkout`, `every_merges`, `max_age_h` | | the full tier after merge: what runs, in which dedicated checkout, how often |
| `[permissions]` | see Permissions | | |
| `[env]` | string → string | | added to the worker's environment |
| `[runners]` | `pools` (array, required), `allow_public` (bool, false) | | this repo's runner pools: see Runners |

### Where a repo is checked out
A repo is identified by its `remote`; where it sits on disk is the machine's business. The checkout is the first of:

1. `[repos.<name>] path` in `.foreman/local.toml`;
2. `path` in `repos/<name>.toml`;
3. `<repos_dir>/<name>`, with `repos_dir` from `.foreman/local.toml`, else `workspace.toml`, else `.foreman/repos`.

`foreman sync` clones any checkout that is missing from its `remote` and runs `git fetch --prune origin` in the
rest (`--no-fetch`: clone only; name repos to limit it). It never touches a working tree or a branch, and it refuses
a checkout whose `origin` is a different repository from `remote`. `foreman doctor` says which rule placed each repo.

Relative paths are from the workspace's main checkout: in a git worktree of the workspace they resolve as they do
in the workspace itself, so every worktree shares one set of checkouts and one `.foreman/local.toml`.

### .foreman/local.toml (optional, this machine only)
Gitignored. For checkouts that already exist somewhere else on this machine:

```toml
repos_dir = "C:/git"          # every repo without a path of its own is at C:/git/<name>

[repos.app]
path = "D:/work/app"          # this one is somewhere else
```
A `[repos.<name>]` table for a repo the workspace does not have is an error.

Whether this machine hosts runners is said here too (see Runners):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `runners.host` | bool | false | this machine runs pools; absent or false, it hosts nothing |
| `runners.max_running` | int ≥1 | 2 | runner containers at once, across all repos |
| `runners.repos` | array of repo names | every repo with pools | host only these; a name the workspace does not have is an error, one with no pools a warning |
| `runners.runtime` | `auto` \| `wslc` \| `docker` | `auto` | what runs the containers. `auto`: `wslc` when it is on PATH and no hosted environment uses `docker = "socket"`, else `docker` when its daemon runs Linux containers. A named runtime is never swapped for the other |
| `runners.wslc`, `runners.docker` | strings | `wslc`, `docker` | the executables |

### .foreman/repo.toml (optional, in the product repo)
May hold only `[tiers]`, `escalate` and `[full]` (never `[runners]`: a repo does not grant itself a place on a
machine). Each key present replaces the workspace's value for that repo; the
rest (path, caps, profile, permissions) always comes from the workspace. `foreman tier` and `foreman doctor` say
which file a repo's tier map came from.

## Tiers
```toml
[tiers]
unknown = "fast"          # tier for a path no rule matches (never let it be lint)
rules = [                 # first match wins: specific before general
  { glob = "docs/**", tier = "lint", why = "prose only" },
  { glob = "src/net/**", tier = "seam" },
  { glob = "src/**", tier = "fast" },
]
[tiers.commands]          # {base} and {head} are substituted
lint = "make lint"
fast = "make test BASE={base}"
seam = "make test-integration"
full = "make test-all"
```
Tiers rank `lint < fast < seam < full`; a change takes the highest of its paths' tiers.

### Globs
Repo-relative, gitignore-style: a pattern containing `/` is anchored at the root (`docs/**`); one without matches
the basename at any depth (`*.md`); `**` spans directories (including none); `*` and `?` stay in one segment; a
trailing `/` means everything under it; `{a,b}` alternatives expand.

## Runners
Self-hosted Actions runners, per repo, on a machine that volunteers. [runners.md](runners.md) is the design. All of it is
built as of 0.1.11.

`[runner_envs.<name>]` in `workspace.toml`, a recipe that names no repo:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `image` | string | required | the container image a runner of this environment runs in |
| `build` | string | | a directory in the workspace holding a `Dockerfile` the image is built from (checked to exist) |
| `labels` | array of strings, each `^[A-Za-z0-9][A-Za-z0-9._-]*$` | `["foreman-<name>"]` | labels a job's `runs-on` must carry. `self-hosted` and `foreman` are always added, so neither may be listed; nor may a hosted runner's name, nor a label of another environment (compared without case) |
| `docker` | `none` \| `dind` \| `socket` | `none` | whether a job can use Docker: not at all, a private daemon, or the host's own. `dind` starts the container with every capability (`--privileged` on Docker, `--cap-add ALL` on `wslc`); the image must start the daemon itself, so such an environment sets `command`. `socket` is Docker only |
| `allow_host_docker` | bool | false | must be true for `docker = "socket"` |
| `cpus` | number > 0 | no limit | CPU limit per runner |
| `memory` | string, `^[0-9]+[mg]$` | no limit | memory limit per runner, e.g. `"8g"` |
| `caches` | array of absolute container paths | `[]` | each gets a volume per repo and environment that outlives runners, shared by every runner of that pool at once: do not cache what two processes cannot share (a Docker daemon's data directory) in a pool with `count` above 1. The image should already hold each path, owned by the user jobs run as: a new volume takes its ownership from the image |
| `command` | array of strings | `["/bin/sh", "-c", "exec ./run.sh --jitconfig \"$RUNNER_JITCONFIG\""]` | what the container runs. The runner's one-job configuration is in the environment variable `RUNNER_JITCONFIG`; the default suits an image whose working directory is the Actions runner's folder |
| `[runner_envs.<name>.env]` | string → string | | environment variables for the runner's container; not for secrets |

A pool, one entry of `pools` under `[runners]` in `repos/<name>.toml` (the repo needs a `remote`):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `env` | string | required | a `[runner_envs.<name>]`; one pool per environment per repo |
| `count` | int ≥0 | 1 | runners wanted at once; 0 pauses the pool |
| `variable` | string, `^[A-Z][A-Z0-9_]*$` | `RUNS_ON_<ENV>`, upper case, `-` as `_` | the repo's Actions variable its workflows read to choose a runner; distinct within a repo |
| `hosted` | string | `ubuntu-latest` | the hosted runner the same jobs use when routed away from this machine |

```toml
# workspace.toml
[runner_envs.build]
image = "local/runner-build:1"
caches = ["/home/runner/.cache"]

# repos/app.toml
[runners]
pools = [{ env = "build", count = 2 }]

# .foreman/local.toml
[runners]
host = true
```

`foreman runners check [repo ...]` reads each checkout's `.github/workflows/*.yml` and `*.yaml` line by line and
classes every job's `runs-on`: `pool` (this repo's labels, or the pool's variable), `hosted`, `unmatched` (labels
no environment of the repo has: the job would wait for ever; exit 1) or `unreadable` (a matrix or an expression: a
line scan does not guess). For a hosted job a pool can take, it prints the `runs-on` line to use. `foreman lint`
warns about `unmatched` and `unreadable` jobs in the repos this machine hosts. `foreman doctor`, on a machine that
hosts, reports the runtime `auto` chose and why, the pools' total against `max_running`, and for each hosted repo
its visibility and whether `gh` has the admin right a runner needs; a public repo fails without `allow_public`;
and each hosted environment's image: missing fails, older than `image_max_age_d` warns.

The commands that act run only where `.foreman/local.toml` says `host = true`; elsewhere they say so and exit 0.

| Command | Does |
|---|---|
| `foreman runners build [env ...]` | builds (`build` set) or pulls each image in this machine's runtime; `wslc` and Docker keep separate images |
| `foreman runners status [repo ...]` | per pool: wanted, idle, busy, starting, short and why; leftovers `prune` would remove. `--json`. Reads only |
| `foreman runners up [repo ...]` | one pass. Per hosted repo: refuses it if public without `allow_public` or if `gh` has no admin right; removes exited containers and this machine's offline registrations; starts runners until each pool has `count` or the machine has `max_running`, one per pool in turn; stops idle runners above `count`, newest first. A second pass with nothing changed does nothing. `--dry-run`. Never builds or pulls: a missing image is an error naming `runners build` |
| `foreman runners down [repo ...]` | removes idle runners' registrations and stops them; a runner with a job is left to finish (`--now` stops it and fails the job); `--volumes` also removes the repo's cache volumes. The repo stays down (a file under `.foreman/run/runners/`) until `runners up <repo>` names it |
| `foreman runners prune [repo ...]` | removes this machine's offline registrations that have no container here, and containers whose registration is gone. `--dry-run` |
| `foreman runners watch` | `up` every `[reconcile] interval_s` (`--interval`) until Ctrl-C or `.foreman/run/RUNNERS_STOP` exists. A runner ends after its one job; this starts the next. `foreman reconcile watch` runs the same pass each tick on a machine that hosts. A line that only repeats the pass before is printed once |

Two commands work on any machine, hosting or not, because they are about the repository and not about runners:

| Command | Does |
|---|---|
| `foreman runners route <repo> local\|hosted [--env E]` | `local` sets the pool's Actions variable to the environment's labels as a JSON list; `hosted` deletes it, so jobs fall back to the pool's `hosted` runner. It is a repository setting: without `--yes` it only says what it would change. Runs already queued keep the runner they were queued for. `runners status` shows where each pool is routed, and says when a variable sends jobs here while no runner is up |
| `foreman runners workflows <repo> [--env E] [--file NAME ...]` | in a worktree of its own, from the remote default branch, on branch `foreman/runners`: rewrites each `runs-on` whose whole value is one plain label equal to a pool's `hosted` into `${{ fromJSON(vars.<VARIABLE> \|\| '"<hosted>"') }}`, keeping indentation, comments and line endings; lists every `runs-on` it left alone and why; commits and prints the diff. `--file` limits it to the named workflow files. Nothing leaves the machine. With `--open` it pushes the branch and opens a pull request by the repo's landing mode (`local-merge`: the branch only); it never merges and never touches the variable. It refuses beside an in-flight task whose `writes` may overlap `.github/workflows/**`, and when the branch already exists (then `--open` publishes that branch). Nothing to rewrite leaves no branch |

The rewritten workflow behaves exactly as before until the variable is set, so its pull request can merge before
any runner exists; after that, moving a repo's jobs between this machine and hosted runners is `runners route`,
not a commit.

Each runner is one container for one job. For every start, foreman asks the forge through `gh api` for a
just-in-time configuration and hands it to the container through the child process's environment: it is never on a
command line, in a file, or printed. A runner's name carries four characters derived from the machine's name, so
two machines hosting one repo never remove each other's registrations.

## profiles/&lt;name&gt;.toml
| Key | Type | Meaning |
|---|---|---|
| `extends` | profile name | inherit; tables merge, lists concatenate, scalars override; cycles are errors |
| `description` | string | |
| `role` | `worker` \| `reviewer` \| `coordinator` | sets `FOREMAN_ROLE` |
| `model` | string | passed at dispatch as `--model`, which wins over `ANTHROPIC_MODEL`. An alias (`opus`, `sonnet`) moves when Claude Code does; a full model id stays put |
| `fallback_model` | string | passed as `--fallback-model`: comma-separated models for a turn when the main one is overloaded or unavailable. The task still records `model` |
| `effort` | `low` … `max` | passed at dispatch. The variable `CLAUDE_CODE_EFFORT_LEVEL` wins over it; `foreman doctor` warns when it is set |
| `permission_mode` | `default`, `acceptEdits`, `plan`, `auto`, `dontAsk`, `bypassPermissions` | the settings' `permissions.defaultMode` |
| `max_hours` | number ≥0.1, 8 | hours from dispatch, by the clock, after which the reconciler stops the worker (needs the `kill-switch` hook and `foreman reconcile` running): its tools are refused and it ends with its Report. The count starts again when a worker that waited for input is answered |
| `allowed_tools`, `disallowed_tools` | strings | tool allow and deny lists |
| `hooks` | `write-scope`, `steer`, `kill-switch`, `report-check` | which worker hooks `foreman dispatch` writes into the worker's settings |
| `add_dirs` | strings | extra directories for the worker |
| `[permissions]` | see Permissions | |

### Removed in 0.2.0
These were accepted and read by nothing, so a workspace could look limited when it was not. Each is now an error that
says what to do: `max_turns`, `max_budget_usd` and `plugins` in a profile, `[worktree]` in a repo file,
`rotate_on_milestone` in `workspace.toml`. New workspaces no longer get `profiles/reviewer.toml` or
`profiles/coordinator.toml`: the reviewer is the plugin's agent, and a coordinator is the owner's own session.

## Permissions
The same table in workspace, repo and profile files:
```toml
[permissions]
allow = ["Read(./src/**)"]          # Claude Code permission rules, verbatim
ask = []
deny = ["Edit(./generated/**)"]
allow_commands = []                  # shell command globs: each becomes Bash(...) and PowerShell(...)
ask_commands = []
deny_commands = ["make test-all*"]
```
Layers, lowest first: engine baseline → workspace → repo → profile. Deny wins over allow and ask from any layer.
The baseline denies pushing and opening or merging pull requests: landing pushes, from the coordinator. Rules match
command text, so an unusual spelling (`git -C <dir> push`) gets past them; they stop slips, not a determined worker.
`foreman explain <task>` (or `--repo R --profile P`) shows every rule with its source; `--json` prints the settings
a worker would be started with.

## Task frontmatter
| Key | Meaning |
|---|---|
| `id` | `^[a-z0-9][a-z0-9-]*$`; equals the file name |
| `title`, `repo`, `status` | required; status is one of draft, ready, claimed, working, review, landing, done, blocked, dropped |
| `writes`, `reads` | globs; required for a writing task; in-flight tasks of one repo must not overlap unless `depends_on` chains them (directly or through other tasks) |
| `depends_on` | task ids |
| `tier` | the tier the change is expected to need |
| `profile` | overrides the repo's profile |
| `base` | a ref (branch, tag, commit) the worker's worktree branches from instead of the default branch; dispatch gives the worker a WorktreeCreate hook for it, and `land check` judges scope and tier on the commits after it |
| `round`, `previous_branches` | set by `foreman dispatch --again`, never by hand: the round the current worker is on (2 and up) and the earlier rounds' branches, oldest first. The newest is the base of the current round's branch; `base` stays what landing judges scope from |
| `writer`, `session`, `started`, `lease_until`, `branch`, `worktree` | set by `foreman dispatch`; `started` is what the profile's `max_hours` counts from |
| `model`, `effort`, `claude_version` | set by `foreman dispatch`: what the current round was started with. With the version, an alias names one model |
| `reviews` | set by `foreman land review`, one line per verdict: the round, the verdict, and the model, effort and Claude Code version it judged |
| `verified_commit`, `verified_command`, `verified_exit`, `verified_seconds`, `verified_at` | set by `foreman land verify`: the tier's command as foreman itself ran it, and on which commit. `land open` needs exit 0 at the branch's last commit |
| `pr` | set by `foreman land open` |
| `plan` | path of the plan it belongs to |
| `blocked_on` | who or what it waits for |
| `created`, `updated` | ISO-8601 UTC |

## Decision frontmatter
`decisions/YYYY-MM-DD-<slug>.md`, from `foreman decision new`: `date`, `status` (proposed | accepted | superseded),
`supersedes` (decision file stems), `superseded_by`, `repos`. `--supersedes` sets the old record's `status` and
`superseded_by`, so "what replaced what" is a lookup, not a reading of history.
