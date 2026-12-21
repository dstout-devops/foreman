# Self-hosted runners (proposal)

**Status: partly built.** 0.1.8: the configuration keys, `foreman runners check`, and the `lint` and `doctor`
checks marked *(0.1.8)*. 0.1.10: `runners build`, `status`, `up`, `down` and `prune` over `wslc` or Docker, and
`doctor`'s image check. 0.1.11: `runners watch` and the pass in `reconcile watch`, `route`, `workflows`. Every
command in section 3 now exists. 0.1.12: `dind` on `wslc`, and `workflows --file`.
[config.md](config.md) is the reference for what is built; where it and this document differ, it is right. The owner answered the open
questions on 2026-12-20; section 8 records the answers and what is still to verify.

The aim: a repo keeps using GitHub Actions (workflows, checks on pull requests, the Actions tab), while the jobs run
on the owner's machine and not on hosted minutes. foreman keeps a small pool of runners per repo on a machine that
volunteers for it, and checks that the repo's workflows ask for them.

Facts this rests on, checked 2026-12-20; re-check before building:
- An account that is not an organisation can register a runner to **one repository only**. Runners shared between
  repositories exist only for organisations (and enterprises).
- A runner takes one job at a time. A job waits in the queue while no online runner carries every label in its
  `runs-on`, and fails after about a day of waiting. GitHub has no built-in fallback to a hosted runner.
- `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` returns a just-in-time configuration for one
  runner that takes one job and is then removed from the repo by GitHub. It needs admin rights on the repo. (The
  organisation form of this endpoint was read in GitHub's documentation; confirm the repository form's exact path.)
- Windows has two ways to run a Linux container: `wslc`, the container command that is part of WSL (generally
  available since September 2026, no separate engine to install), and Docker (Docker Desktop). Their commands are
  alike but not the same, and `wslc` is the younger.
- Self-hosted minutes cost nothing today. GitHub announced a per-minute charge for them in private repositories in
  December 2025 and postponed it; see decision 9.

## 1. Model

| Term | What it is | Where it is said |
|---|---|---|
| **Runner environment** | a named recipe for what a job gets: an image, the labels that select it, whether the job may use Docker, limits, caches. It names no repo. | `workspace.toml`, `[runner_envs.<name>]` (shared) |
| **Pool** | "this repo wants `count` runners of environment E". A repo may have several pools, one per environment. | `repos/<name>.toml`, `[runners] pools` (shared) |
| **Host** | a machine that volunteers to run pools, and how many runners it will run at once. | `.foreman/local.toml`, `[runners]` (this machine only, gitignored) |
| **Runner** | one container: registered to one repo, with one environment's labels, for one job. It is made, takes a job (or is stopped idle), and is gone. It is never reused and never configured by hand. | nowhere: it is derived, see below |

**Per environment** means per runner environment: the recipe is written once and any repo may ask for it. **Per
repository** means every runner is registered to exactly one repo and only ever sees that repo's jobs, secrets and
code. A "shared" environment is therefore a shared *recipe*; the runners made from it are still separate, one
registration and one container each. Truly shared runners need an organisation (decision 8).

**Labels.** A runner carries `self-hosted`, `foreman`, and its environment's `labels` (default `foreman-<env>`).
Because a runner belongs to one repo, labels only need to be distinct within a workspace, and a job can never land
on another repo's runner whatever it writes in `runs-on`.

**How many.** `count` is the number of that repo's jobs that can run at once in that environment. The host's
`max_running` caps the total across every repo. When the cap is below the sum of the counts, pools are filled one
runner at a time in repo-name order, so every pool gets its first runner before any gets its second, and `status`
says which pools are short.

**What is shared and what is not.** That a repo's jobs may run on environment E is a fact about the repo, so it is
committed in the workspace. Which machine hosts runners is a fact about a machine, so it is in `.foreman/local.toml`
beside the checkout paths: a clone of the workspace on another machine hosts nothing until that machine says
`host = true`. Two machines may both host; GitHub gives a job to whichever runner is free.

**`[resources]`.** Resources count *writing tasks* and decide what `dispatch` may start. Runners are not tasks and
take no part in them. The machine's capacity for runners is `max_running`, a machine fact. Nothing in this proposal
makes workers and runners compete for one budget; if that turns out to matter it is a later change.

**No state of its own.** foreman records nothing about runners in the ledger. What should exist comes from the
configuration; what does exist comes from the container runtime (containers labelled `foreman.workspace`,
`foreman.repo`, `foreman.env`) and from GitHub (the repo's runner list, names starting with the workspace's prefix). Every command
compares the two and acts on the difference, so a crash, a reboot or a second terminal cannot leave it confused.

**The full tier.** `foreman full` already runs a repo's full tier locally after merge. Runners do not replace it: a
workflow on a local runner is what a pull request sees; `foreman full` is what the ledger records and bisects.

## 2. Configuration

### workspace.toml
| Key | Type | Default | Meaning |
|---|---|---|---|
| `[runner_envs.<name>]` | table; `<name>` matches `^[a-z0-9][a-z0-9-]*$` | | a runner environment, below |
| `[runners]` | `name_prefix` (string, `fm-<workspace name>`), `image_max_age_d` (int ≥1, 30) | | how runners are named on GitHub and in Docker; how old an environment's image may be before `doctor` warns (a runner too old is refused by GitHub) |

`[runner_envs.<name>]`:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `image` | string | required | the container image a runner of this environment runs in. It must contain the Actions runner and whatever a job needs that a workflow step cannot install |
| `build` | string | | a directory in the workspace holding a Dockerfile; `foreman runners build` builds `image` from it. Without it the image is pulled |
| `labels` | array of strings, each `^[A-Za-z0-9][A-Za-z0-9._-]*$` | `["foreman-<name>"]` | labels a job's `runs-on` must carry to get this environment. `self-hosted` and `foreman` are always added. No label may appear in two environments |
| `docker` | `none` \| `dind` \| `socket` | `none` | whether a job can use Docker: not at all; a private daemon that dies with the runner; or the host's own daemon (section 6: that is the host) |
| `allow_host_docker` | bool | false | must be true for `docker = "socket"`, so the dangerous choice is never one word away |
| `cpus` | number > 0 | no limit | CPU limit per runner |
| `memory` | string, `^[0-9]+[mg]$` | no limit | memory limit per runner, e.g. `"8g"` |
| `caches` | array of absolute container paths | `[]` | each gets a named volume per repo and environment that outlives runners (dependency and tool caches). Never shared between repos |
| `[runner_envs.<name>.env]` | string → string | | environment variables for the runner's container. Not for secrets: the workspace is committed |

### repos/&lt;name&gt;.toml
| Key | Type | Default | Meaning |
|---|---|---|---|
| `[runners]` | table | | this repo's pools; absent means the repo uses no local runners |
| `runners.pools` | array of tables | required in `[runners]` | one per environment, keys below |
| `runners.allow_public` | bool | false | foreman refuses to run a runner for a repo GitHub reports as public unless this is true (section 6) |

A pool:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `env` | string | required | a `[runner_envs.<name>]` of the workspace; one pool per environment per repo |
| `count` | int ≥0 | 1 | runners wanted at once; 0 pauses the pool without deleting it |
| `variable` | string, `^[A-Z][A-Z0-9_]*$` | `RUNS_ON_<ENV>`, upper case, `-` as `_` | the repo's Actions variable its workflows read to choose a runner (section 5) |
| `hosted` | string | `ubuntu-latest` | the hosted runner the same jobs use when routed away from this machine |

`[runners]` is not accepted in a product repo's `.foreman/repo.toml`: a repo does not grant itself a place on the
owner's machine.

### .foreman/local.toml
| Key | Type | Default | Meaning |
|---|---|---|---|
| `[runners]` | table | | absent: this machine hosts nothing |
| `runners.host` | bool | false | this machine runs pools |
| `runners.max_running` | int ≥1 | 2 | runner containers at once, across all repos |
| `runners.repos` | array of repo names | every repo with pools | host only these; a name the workspace does not have is an error |
| `runners.runtime` | `auto` \| `wslc` \| `docker` | `auto` | what runs the containers. `auto`: `wslc` when it is on PATH and can do what this machine's environments need, else `docker` (section 4) |
| `runners.wslc`, `runners.docker` | strings | `wslc`, `docker` | the executables |

### Example
```toml
# workspace.toml
[runner_envs.build]
image = "local/runner-build:1"
build = "runners/build"          # runners/build/Dockerfile in the workspace
caches = ["/opt/hostedtoolcache", "/home/runner/.cache"]
cpus = 4
memory = "8g"

# repos/app.toml
[runners]
pools = [{ env = "build", count = 2 }]

# .foreman/local.toml
[runners]
host = true
max_running = 3
```

### Schema changes
| File | Change |
|---|---|
| `common.json` | `$defs/runner_env` (the environment table, `additionalProperties: false`, `image` required) and `$defs/runner_pool` |
| `workspace.json` | `runner_envs`: object, `propertyNames` the name pattern, values `$ref` `runner_env`; `runners`: `name_prefix`, `image_max_age_d` |
| `repo.json` | `runners`: object, `pools` required (array of `runner_pool`, at least one), `allow_public` |
| `repo-override.json` | none, deliberately |
| `local.json` | `runners`: `host`, `max_running`, `repos`, `runtime`, `wslc`, `docker` |

Every key is new and optional, so no existing workspace changes meaning; by the versioning rule this is not a
breaking change. Each key gets a row in `docs/config.md` and a test, and the second-workspace test gains a case with
no runners at all.

## 3. Commands

All under `foreman runners`. Commands that talk to GitHub or the container runtime act only when this machine has `host = true`;
elsewhere they say so and exit 0. None writes the ledger.

| Command | Does |
|---|---|
| `runners status [repo...]` | per pool: wanted, running idle, running a job, short, and why; runners registered on GitHub under the prefix with no container here; where each pool's variable points. Reads only. `--json` |
| `runners build [env...]` | builds (`build` set) or pulls each environment's image, in the runtime this machine uses (the two keep separate image stores). Idempotent: the runtime's own cache |
| `runners up [repo...]` | one reconcile pass, below. `--dry-run` prints what it would start and stop |
| `runners watch` | `up` every `[reconcile] interval_s` until Ctrl-C or `.foreman/run/RUNNERS_STOP` exists. A runner's container ends after its one job; this is what starts the next |
| `runners down [repo...]` | stops idle runners and removes their registrations; leaves a runner with a job to finish (`--now` stops those too, failing their jobs). After `down`, `up` starts nothing for those repos until `up` is asked by name again, so `watch` does not undo it |
| `runners prune [repo...]` | removes registrations under the prefix that have no container on this machine and are offline, and containers whose registration is gone. `--dry-run` |
| `runners check [repo...]` | reads each checkout's workflow files and reports every job's `runs-on` against the repo's pools (section 5). Reads only, no network |
| `runners workflows <repo> [--env E]` | prepares the workflow change as a branch: rewrites the `runs-on` lines it is sure of and prints the diff and what it left alone. `--open` pushes the branch and opens a pull request; it never merges (section 5) |
| `runners route <repo> local\|hosted [--env E]` | sets the pool's Actions variable (section 5). Changes a repository setting, so it is an outward action: it prints what it will set and needs `--yes` |

`runners up`, step by step, for each repo this machine hosts:
1. Refuse the repo, with a reason, if it has no `remote`, is `local_only`, is public without `allow_public`, or
   `gh` has no admin right on it. A refused repo never stops the others.
2. List the containers labelled for this workspace and repo, and the repo's runners on GitHub under the prefix.
3. Remove what is dead: exited containers; a registration that is offline with no container here.
4. For each pool, while fewer than `count` are running and the machine is under `max_running`: ask GitHub for a
   just-in-time configuration (name `<prefix>-<env>-<8 random hex>`, the pool's labels), and start one container
   from the environment's image with it. The configuration goes from `gh`'s output to the container's environment
   in memory; it is never written to disk, logged or printed (section 6).
5. Stop idle runners above `count` (a lowered count, a removed pool), newest first.
6. Print one line per change, or nothing.

It is idempotent: a second run with nothing changed does nothing, and two runs at once can at worst start one
runner too many, which the next pass stops while idle. A missing image is an error naming `runners build`; `up`
never builds or pulls, so it stays fast and never downloads anything unasked.

That a repo is `down` is the one thing kept on disk: a file `.foreman/run/runners/<repo>.down`, on this machine
only, which `up <repo>` by name removes. (An earlier draft kept it as a stopped placeholder container; a file is
plainer and survives a change of runtime.)

As built in 0.1.10, a runner's name is `<prefix>-<env>-<machine>-<8 random hex>`, where `<machine>` is four
characters derived from the machine's name: `up` and `prune` remove only registrations carrying their own
machine's, so two hosts of one repo cannot remove each other's runner in the seconds before it comes online. `up`
removes an idle runner by deleting its registration first and stopping the container only if the forge agreed,
which it does not for a runner that has just taken a job.

**`foreman reconcile watch`** runs the same pass each tick when this machine hosts, so one terminal keeps both
workers and runners going (decision 4).

### `foreman lint` (offline, errors unless marked) *(0.1.8)*
Also errors: an environment name outside the pattern, `cpus` not above 0, a cache path that is not absolute, an
empty `pools`, two pools of one repo sharing a variable.
- a pool's `env` is not a `[runner_envs]` table; two pools of one repo name the same environment
- a label in two environments; a label that is `self-hosted`, `foreman` or a hosted runner's name
- `docker = "socket"` without `allow_host_docker = true`
- `[runners]` on a repo with no `remote`, or with `local_only`
- `build` names a directory with no Dockerfile
- `.foreman/local.toml` hosts a repo the workspace does not have, or one with no pools (warning)
- warning: a hosted repo's checkout has a workflow job whose `runs-on` foreman cannot match to a pool or a hosted
  runner (the same finding `runners check` explains in full)

### `foreman doctor`
Always: environments and pools are consistent (as lint). When this machine hosts, also (the first two and the
last *(0.1.8)*; images, pool state and routing come with the commands that make them):
- which runtime `auto` chose and why; that it is on PATH and can start a Linux container; for `wslc`, that the WSL
  version has it; for `docker`, that the daemon answers
- an environment this machine hosts that the chosen runtime cannot run (for one, `docker = "dind"` where the
  runtime has no privileged containers)
- `gh` is authenticated and has admin on every hosted repo; each repo's visibility against `allow_public`
- every environment's image exists locally; its age against `image_max_age_d`
- per pool: wanted against running; stale registrations; where the routing variable points, and a warning when it
  points here while the pool has no runner
- total wanted against `max_running`

When it does not host, one line: "this machine hosts no runners" (and nothing at all in a workspace that defines
no environment and no pool). `doctor` never changes anything.

## 4. Lifecycle on a Windows machine

The machine in mind: Windows 11 with WSL 2, Docker Desktop, Git Bash and PowerShell. Two ways to run a runner
there:

| | A container per job (ephemeral) | A host process or Windows service |
|---|---|---|
| What the job runs on | Linux, like a hosted `ubuntu-latest` runner; the same workflow runs in both places | Windows. A workflow written for Linux needs a Windows variant: shells, paths, line endings, tool names |
| What a job can touch | its container, its cache volumes, the network | everything the runner's Windows account can: the owner's files, git and `gh` credentials, SSH keys, other checkouts, the workspace |
| What one job leaves for the next | nothing but the cache volumes | everything: files in the work folder, installed tools, background processes, changed configuration |
| Runner credentials | live inside one container for one job, then GitHub has already removed the runner | a long-lived credential file in the runner's folder on disk |
| Tools | in the image, or installed by workflow steps | installed on the owner's machine and kept current by hand; a C compiler for Windows is one more thing to install |
| `container:` jobs and service containers | possible with `docker = "dind"` | not for Linux containers |
| Needs | a container runtime; something to start the next runner (`watch`) | the runner's own service; nothing from foreman once installed |
| Survives a reboot | when `watch` (and, with Docker, Docker Desktop) is started again | yes, as a service |
| Start-up cost per job | a container start, a few seconds | none |
| Updates | rebuild or pull the image; the runner does not update itself in a container | the runner updates itself |

**Decided: a container per job.** It is the only one of the two where a workflow stays portable between this
machine and a hosted runner, which the fallback in section 5 depends on, and the only one where a job cannot read
the owner's credentials. Its cost is that something has to keep the pool filled. The host-process form is not
designed.

### Which container runtime
**Decided: `wslc` first, Docker as the fallback.**

| | `wslc` | Docker (Docker Desktop) |
|---|---|---|
| Needs | WSL at a version that has it; nothing else installed or running | Docker Desktop installed, started at login, and running |
| Licence and weight | part of Windows | a separate product with its own terms, updates and background virtual machine |
| Maturity | new in 2026; restart policies and compose are missing (neither is used here) | long established |
| Unknown until tried | labels and filtering by label, CPU and memory limits, named volumes, passing environment without a command line, privileged containers | none |

The engine reaches a runtime through one small set of operations: build or pull an image, say whether an image
exists and how old it is, run a container (name, labels, environment, limits, volumes, removed on exit), list
containers by label, stop one, remove one, remove a volume. Each runtime is one implementation of that set; nothing
else in the engine knows which is in use.

`runtime = "auto"` resolves, per machine, on every command:
1. `wslc`, when the executable is found and it supports every operation above that this machine's hosted
   environments need;
2. otherwise `docker`, when its daemon answers;
3. otherwise an error naming both.

It never mixes: one machine's runners all use one runtime at a time, so "what exists" is one list. If the choice
changes (WSL updated, Docker Desktop stopped), `status` shows runners left under the other runtime and `down`
stops them there. Where `wslc` lacks an operation, the fallback is the whole machine to Docker, not a degraded
`wslc`: a missing limit or label is never silently dropped. Until labels are confirmed in `wslc`, the container's
name (`<prefix>-<env>-<hex>`, with the repo in a second label or, failing that, in the name) is enough to list by.

What follows from a container per job:

- **The runtime must be up.** WSL starts on demand; Docker Desktop starts at login, not at boot. Either stops when
  the machine sleeps. While it is down the runners are offline and jobs queue (section 5 says what then). `doctor`
  reports it.
- **The work folder stays inside the container**, not on a Windows path mounted into it: mounted Windows folders
  are slow under WSL 2 and bring Windows line endings and file modes into a Linux job.
- **Caches are named volumes**, one per repo, environment and path. They make the second job fast and are the one
  thing a job can leave behind, so they are never shared between repos, and `runners down --volumes` deletes them.
- **Each runner is one `run`, removed on exit,** with the pool's limits, the foreman labels, and no host mounts.
  Stopping one is the runtime's `stop`; an idle runner that is stopped is then removed from GitHub by `prune` or the next `up`.

### How tools reach a job
| Way | Good for | Cost |
|---|---|---|
| In the environment's image (a Dockerfile in the workspace, starting from the Actions runner image) | what a workflow step cannot or should not install: a C compiler and linker, `make`, `git`, system libraries. A hosted runner image has these already; the bare runner image does not | the image is the workspace's to keep current; `image_max_age_d` nags |
| Installed by the workflow's own set-up steps, as on a hosted runner | language toolchains and package managers at the version the repo pins; code generators installed by the language's own tool | a download per job unless the tool cache is one of the environment's `caches` |
| Docker inside the job | jobs that build images, use `container:` or services | `docker = "dind"` or `"socket"`, with the risks in section 6 |

**Decided:** the image holds only what a hosted runner would also have had preinstalled; everything
versioned stays in the workflow. Then one workflow file is right in both places, and the repo, not the machine,
says which toolchain version it builds with. A job that needs a C compiler to run its tests (a race detector, a
native extension) gets it from the image; no Docker is needed for that.

Docker for jobs, when a repo does need it:
- `dind`: the runner's container gets its own Docker daemon (a privileged container, inside the runtime's virtual
  machine, not on Windows itself). Whether `wslc` allows this is unverified; a machine hosting such an environment
  falls back to Docker until it is. Images and containers a job makes die with the runner. Nothing of the host's is
  visible. Slower: no image cache between jobs unless a cache volume holds the daemon's data.
- `socket`: Docker only. The host daemon's socket is mounted into the runner. Fast, and equal to handing the job the machine:
  whoever can talk to that socket can start a container that mounts any shared drive. Also awkward in practice:
  a `container:` job asks the host daemon to mount the runner's work folder, which the host daemon cannot see.

## 5. Configuring the repository

A job reaches a local runner by its labels: `runs-on: [self-hosted, foreman-build]`. Three ways for foreman to be
involved in that line:

| | Pros | Cons |
|---|---|---|
| foreman edits the workflow files in the checkout | one command | unreviewed; bypasses the repo's landing mode |
| **foreman opens a pull request** (decided) | one command, and the change is still reviewed and merged by the owner | the core is stdlib-only and has no YAML parser, so it edits by pattern; it is the one place the engine itself changes a product repo's files |
| foreman checks, an ordinary task changes | nothing new in the engine | two steps for a change that is mechanical |

**`runners check`** scans `.github/workflows/*.yml` and `*.yaml` in the repo's checkout line by line for
`runs-on:` and classes each job: uses a pool of this repo (by labels or through the pool's variable); uses a hosted
runner; names labels no environment has (an error: that job would queue for ever); or is something the scan cannot
read (a matrix, an expression it does not know: a warning, never a guess). Being a line scan, it is honest about
what it did not understand.

**`runners workflows <repo>`** makes the change, within limits that keep a pattern edit safe:
1. Refuses if the repo has no pools, or if the branch `foreman/runners` already exists (finish or delete that one
   first).
2. Adds a worktree of its own from the remote default branch, on branch `foreman/runners`. The main checkout and
   every worker's worktree are untouched.
3. In files under `.github/workflows/` only, rewrites a `runs-on` line only when the whole value is one plain
   scalar equal to a pool's `hosted` label (`runs-on: ubuntu-latest`, quoted or not), to that pool's expression
   (below). Indentation, comments and line endings are kept. Nothing else in the file is touched. When two pools
   share a `hosted` label, `--env` says which; without it the command refuses.
4. Lists every `runs-on` it left alone and why (a list, a matrix, an expression, another label). Those are the
   owner's to change by hand or by a task.
5. Commits and prints the diff. Nothing has left the machine.
6. With `--open` only: pushes the branch and opens a pull request by the repo's landing mode (`local-merge` repos
   get the branch and no pull request). It never merges, and never touches the routing variable.

Run again after the pull request merges, it finds nothing to rewrite and says so. The change is inert until
`runners route` sets the variable, so it can be merged before any runner exists. It is not a task: it has no
ledger entry, no worker and no Report; the pull request is its record. In-flight tasks whose `writes` may overlap
`.github/workflows/**` make it refuse, by the same rule that keeps two writers apart.

### Fallback
GitHub will not move a queued job to a hosted runner. The choices:

| | What happens when this machine is off | Cost |
|---|---|---|
| None | jobs wait up to about a day, then fail. Pull requests show pending checks | nothing; simplest; surprising after a week away |
| **A switch in a repository variable** (decided) | whatever the variable says. Routed `hosted`, jobs run on hosted minutes; routed `local`, they wait | one expression in each workflow; flipping the switch is a repository setting |
| Automatic (a first hosted job asks whether a runner is online, then picks) | jobs fall back by themselves | every run spends a hosted minute to ask; asking needs a token with admin rights stored as a secret, since a workflow's own token cannot list runners; two jobs per job |

The switch: the workflow reads the pool's variable and falls back to the hosted label when it is unset.

```yaml
runs-on: ${{ fromJSON(vars.RUNS_ON_BUILD || '"ubuntu-latest"') }}
```

`foreman runners route app local` sets `RUNS_ON_BUILD` to `["self-hosted","foreman-build"]`; `route app hosted`
deletes it. A repo whose variable was never set behaves exactly as before, so the workflow change can land before
any runner exists. Because the workflow is the same in both places, falling back is a setting and not a commit.

It is deliberately not automatic. `route` changes a repository's settings, which is the owner's to approve, and a
machine that is off cannot flip its own switch. `doctor` and `status` warn when a variable points here and the pool
is empty, and `runners down` reminds the owner which variables still point at this machine.

Runs already queued when the switch flips keep the labels they were queued with; they are re-run or cancelled.

## 6. Security

A self-hosted runner runs whatever the workflow says, as written in whatever branch or pull request triggered it.
Anyone who can get a workflow run started on a repo can run code on the runner's host. The rest of this section is
about making "the runner's host" a throwaway container and not the owner's machine.

**Private and public repositories.** In a private repo only collaborators can push or open pull requests, so the
people who can run code on the runner are people already trusted with the code. In a public repo anyone can open a
pull request from a fork, and a pull request can change the workflow it triggers. GitHub's own advice is not to
use self-hosted runners with public repositories. foreman therefore asks GitHub for the repo's visibility on every
`up` and refuses a public repo unless its file says `allow_public = true`; a repo that is made public later loses
its runners at the next pass. `allow_public` does not make it safe. It records that the owner chose it, and should
go with the repository setting that requires approval before any outside contributor's workflow runs.

**Pull requests from forks.** For a private repo, running workflows from fork pull requests is a repository
setting that is off by default; leave it off. Where it is on, a fork's pull request runs on the local runner like
any other. foreman cannot enforce these settings; `doctor` reports them where the API exposes them and otherwise
says to check by hand.

**Why ephemeral.** A runner that lives across jobs lets one job leave something for the next: a changed tool, a
background process, a file in the work folder, a read of the runner's own credentials. With one container per job,
a job starts from the image every time, and by the time a job could misuse the runner's credentials GitHub has
already deleted that runner. The cache volumes are the exception and the reason they are per repo: a job can
poison a cache for later jobs of the same repo, never for another's.

**What a job can reach**, with `docker = "none"`:
- its own container, as the user the image runs jobs as, and that pool's cache volumes
- the network: the internet, the local network, and services listening on the host. A job is on the owner's
  network. Limiting that is Docker network configuration this proposal leaves alone
- the repo's secrets and the workflow's token, as on any runner
- the runner's own credentials, worthless once the job has been taken

It cannot reach the host's files, the owner's `gh`, git or SSH credentials, the workspace, other repos' checkouts
or other runners' containers. With `dind` the job is root in a privileged container: contained by the runtime's
virtual machine, not by the container. With `socket` the job controls the host's Docker and through it every
shared drive: treat it as the job running as the owner.

These limits are a container's, and a container is not a strong boundary against a determined attacker. The
design is fit for the owner's own private repos; it is not a way to run strangers' code.

**Registration.** foreman holds no GitHub credential of its own. For each runner it runs `gh api` with the
owner's existing `gh` login to request a just-in-time configuration: valid for one runner, one job, and only if
used promptly. foreman passes it to the runtime's `run` through the child process's environment (never on a command
line, where other processes could read it), and does not write it to a file, the ledger, `.foreman/run/`, a log or
the terminal. It is visible to anyone who can inspect containers on this machine, which is already someone who can
control the machine's containers. No registration token of the long-lived kind is used, and no token is ever stored as
workspace configuration.

**The runner's own credentials.** Inside the container the runner turns the configuration into its session
credentials, in the container's file system. They leave the machine's disk when the container is removed, which is on exit.
On GitHub's side the runner is deleted when its job ends; a runner that never got a job is deleted by `runners
down`, by `prune`, or by GitHub itself after it has been offline for a day. `runners down` followed by `runners
status` showing no registrations and no containers is the proof that nothing is left; removing the cache volumes
(`down --volumes`) and the images removes the rest.

**What foreman itself may do.** `runners up`, `down` and `prune` add and remove runners on repos, and `runners
workflows --open` pushes a branch and opens a pull request: outward actions, the owner's to start. A worker's baseline permissions deny `foreman runners *`, `gh api` on the runner
endpoints and `gh variable` *(0.1.8)*, so a worker can neither start a runner, mint a configuration nor flip a
route. `runners route` needs `--yes`.

## 7. As an option in the successor

In foreman's successor, where everything is an object of a registered Kind reconciled by a plugin, this would be
one plugin and three Kinds, with no change to the core:

- **RunnerEnvironment**: the recipe (section 2's environment table).
- **RunnerPool**: a repository, an environment, a count, a route. Its status carries what section 3's `status`
  prints.
- **RunnerHost**: a machine that offers capacity; the object a host's agent claims, replacing `.foreman/local.toml`.
- **The plugin**: a runner reconciler that turns pools into containers and registrations, exactly `runners up`,
  holding the forge credential itself so the core never sees one. A runner is not a Kind: it is the plugin's
  private, derived state, as here.

The three questions that carry over unchanged are where the forge credential lives, who may flip a route, and
whether a host is trusted with a given repository. They are not designed here.

## 8. Decisions

Answered by the owner on 2026-12-20. "As proposed" means the answer was this document's recommendation.

| # | Question | Decision | Given up |
|---|---|---|---|
| 1 | What "environment" means | A recipe: image, labels, Docker access, caches. As proposed | GitHub's deployment environments and machines are not modelled |
| 2 | Container per job, or a host process or service | Container per job, **run by `wslc` where it can, by Docker otherwise** (section 4). The runtime preference is the owner's addition | no Windows-native jobs; two runtimes to test |
| 3 | Docker for jobs | `none` by default, `dind` per environment, `socket` only behind `allow_host_docker`. As proposed | a repo needing services pays for `dind` |
| 4 | What keeps the pool filled | The runner pass runs in `reconcile watch` when the machine hosts; `runners watch` exists alone. As proposed | up to one interval's wait for the next runner |
| 5 | Who changes the workflows | **foreman opens a pull request** (`runners workflows --open`). The proposal was check-only | the engine edits product files by pattern, in one narrow place (section 5) |
| 6 | Fallback when no runner is online | A repository variable, flipped by `runners route` on the owner's word. As proposed | nothing falls back by itself |
| 7 | A job's read access to another private repo | Stays a repository secret, narrowed to a read-only deploy key or a single-repo fine-grained token; outside this feature. As proposed | a secret per consuming repo remains |
| 8 | Personal account or organisation | Personal: one registration per repo. As proposed | no shared runners |
| 9 | Billing | Build; read GitHub's billing page before relying on the saving. As proposed | the saving shrinks if GitHub brings back its per-minute charge for self-hosted runners |
| 10 | Where tools live | The image carries only what a hosted runner has preinstalled; toolchains stay in workflow set-up steps, with the tool cache as a volume. As proposed | the first job per toolchain version downloads it |
| 11 | Public repositories | Refused unless the repo's file says `allow_public = true`. As proposed | the flag records a choice, it does not make it safe |
| 12 | How it ships | 0.1.x, in three steps that each stand alone: schema, `lint`, `doctor` and `runners check`; then `build`, `up`, `down`, `status`, `prune`; then `watch`, `route` and `workflows`. As proposed | no version line marks the feature |

### To verify before building
Not decisions: facts this document could not settle, each of which can change a detail above.
- **`wslc`**: tried at version 3.0.5 (2026-12-20) with a throwaway container: labels and filtering by them,
  CPU and memory limits, named volumes, environment taken from the calling process by name, removal on exit, and
  JSON listings shaped like Docker's all work, so one command set serves both runtimes. `--privileged` is refused,
  but `--cap-add ALL` is not, and an image that starts its own daemon runs with it: since 0.1.12 a `dind`
  environment stays on `wslc`. Only `socket` sends a machine to Docker.
- **The just-in-time endpoint**: `POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` (`name`,
  `runner_group_id`, `labels`; admin on the repo, `repo` scope). Tried for real on 2026-12-20 with 0.1.10, `wslc`
  and the forge's own runner image (runner 2.339.1): `runners up` registered one runner on a private repository,
  it came online and idle within twenty seconds with exactly the labels sent (the forge adds none, so sending
  `self-hosted` is needed), a second `up` did nothing, and `runners down` left no registration, container or
  volume. The default `command` works with that image. Not yet tried: a runner taking a job.
- **Billing**: read on the forge's billing pages on 2026-12-20. Self-hosted runner usage is listed as free and as
  not reducing the plan's included usage. The per-minute charge announced for self-hosted runners in private
  repositories (December 2025) is still marked postponed, with no new date; it is neither in effect nor withdrawn,
  so this is worth reading again before relying on the saving.
- **The runner image**: what the bare Actions runner image contains (`git`, a compiler), so the workspace's
  Dockerfile adds only what is missing.
- **Fork pull request settings**: which of them the API lets `doctor` read.
