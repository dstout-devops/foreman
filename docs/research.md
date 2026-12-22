# Research: orchestrating agent work across sessions, worktrees and repos

Compiled 2026-12-19 from the vendors' own docs and engineering posts, papers, and practitioner reports. It is the
evidence behind foreman's design; [architecture.md](architecture.md) says what was built from it. Numbers marked
*vendor* or *anecdote* are self-reported. Re-check this when the model generation changes: Anthropic dropped parts of
its own harness when Opus 4.5 and 4.6 made them unnecessary.

## 1. The problem foreman exists for
A long-lived coordinator session that dispatches workers into worktrees gets compacted again and again, and each
compaction drops decisions, task status and constraints. Separately, a single "full" gate on every change makes a
config or docs edit pay for tiers it cannot affect. All three vendors' guidance points to the same root cause: the
coordinator's memory is its context window, the one place state must not live.

## 2. What the evidence says

### State lives on disk; sessions are disposable
- Compaction keeps about 17% of side constraints; keeping them in a separate store and re-appending them after
  compaction keeps over 90%. After compaction one agent deleted email without approval in 30 of 100 sessions, against
  0 before ("Lost in Context Compaction", arXiv 2608.11242, 2026).
- Anthropic's long-running harness: an initializer writes `init.sh`, a progress file, a JSON feature list with a
  `passes` flag and a first commit; each later session reads `git log` and the progress file and does one feature
  ([effective harnesses](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents),
  2025-11-26). The C compiler: 16 agents, about 2,000 fresh sessions, tasks claimed with lock files in
  `current_tasks/`, about $20k ([building a C compiler](https://www.anthropic.com/engineering/building-c-compiler),
  2026-02-05).
- OpenAI: complex work runs from checked-in execution plans with progress and decision logs
  ([harness engineering](https://openai.com/index/harness-engineering/), 2026-02-11; the ExecPlan cookbook); a 25-hour
  run lived on four files (spec, plans, runbook, status log); Symphony keeps "no database" and rebuilds state from the
  tracker and filesystem every 30 s poll
  ([Symphony](https://openai.com/index/open-source-codex-orchestration-symphony/), 2026-04-27). OpenAI says plainly
  not to use one chat for a whole project.
- Google: "context is a compiled view over a richer stateful system", rebuilt per call from a session log, memory and
  artifacts ([ADK context post](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/),
  2025-12-04); ADK 2.0 moves fixed flow into code and keeps LLMs for judgement
  ([why ADK 2.0](https://developers.googleblog.com/en/why-we-built-adk-20/), 2026-07-01).
- Anthropic's own Projects coordinator works "from recent messages, recent threads, and project memory rather than
  its full history" ([Projects](https://code.claude.com/docs/en/claude-projects)).
- Managed Agents keep the session as an append-only log outside the harness so a crashed harness resumes
  ([managed agents](https://www.anthropic.com/engineering/managed-agents), 2026-04-08).

### Centralised coordination, but only for decomposable work
- Google/MIT, 180 configurations: centralised coordination +80.8% on parallelisable tasks; every multi-agent design
  −39% to −70% on sequential planning; error amplification 17.2x for independent agents, 4.4x centralised (the hub
  validates). Past about 45% single-agent success, coordination returns diminish
  ([scaling agent systems](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/),
  arXiv 2512.08296).
- CAID (manager + engineers in worktrees, test-gated merges): +6 to +26 points at 2-4x cost, no wall-clock saving
  because integration stays serial; 4 engineers beat 2 and 8; without real worktree isolation it scored below a
  single agent (arXiv 2603.21489).
- Anthropic's research system: a lead with parallel subagents beat one agent by 90% on research; agents use ~4x the
  tokens of chat, multi-agent ~15x; tightly coupled coding is a poor fit
  ([multi-agent research](https://www.anthropic.com/engineering/multi-agent-research-system), 2025-06-13).

### Writes single-threaded per area; extra agents as reviewers
- Cognition, 2026: parallel-writer swarms see little real adoption; what works is one writer with read-only helpers
  and a clean-context reviewer that sees only the diff (about 2 bugs per PR, 58% severe). Handoffs break when
  managers over-prescribe, children assume shared state, and discoveries don't reach siblings
  ([multi-agents working](https://cognition.com/blog/multi-agents-working), 2026-04-22).
- Telling each in-flight agent about a concurrent change that landed recovered 82% of interference (arXiv 2609.25396).
- Memory: one page per agent kept 57 of 57 facts, a shared table 41 of 57
  ([components of agent memory](https://www.anthropic.com/engineering/components-of-agent-memory), 2026-11-06). Flat
  files searched by the agent beat vector retrieval for coding agents (arXiv 2605.12493, 2606.04315); typed records
  are needed for "what superseded what" (arXiv 2608.13662).
- MAST: verification failures are about 23% of multi-agent failures; an objective-check step gave +15.6%
  (arXiv 2503.13657). Factory writes a validation contract before splitting work; validators report, never fix;
  validation took 37% of a 16.5 h mission and added 34% more features (*vendor*,
  [Missions](https://factory.com/news/missions-architecture)).

### The bottleneck is review and test quality, not the runtime
- People top out at 3-5 interactive sessions (Symphony's motivation; Willison, Osmani: *anecdote*). Faros, about 22k
  developers: review time 5x, bugs per PR +28%, PRs 51% larger (*vendor telemetry*). METR's 2026 follow-up found no
  reliable speedup for experienced developers and calls its own result weak.
- Every large success (the compiler, Cursor's browser, OpenAI's harness) came down to the test oracle and the
  environment; every published failure to coordination overhead or weak checks.

### Proportionate CI
- Google: presubmit runs fast, reliable tests; slow ones run post-submit with batching, bisection and automatic
  rollback ([SWE book ch. 23](https://abseil.io/resources/swe-book/html/ch23.html)). Meta's predictive selection
  catches over 99.9% of faulty changes at about a third of the tests (arXiv 1810.05286).
- Anthropic: agents pushed CI jobs up 25x in six months
  ([CI strain](https://claude.com/resources/articles/agentic-coding-is-straining-ci-heres-how-we-scaled-test-impact-analysis-at-anthropic));
  at 30k merges a day it tests after merge rather than lock a global queue
  ([source control](https://www.anthropic.com/engineering/redesigning-source-control), 2026-10-13).
- Escalate to the full suite when build or CI config changes or when the selector is unsure; no skip rule is
  perfectly safe.
- Anthropic's code-migration kit: "every referee has a price", so expensive commands are banned from loop agents by
  permission denies, and one runner owns them.

### Tools churn; open formats last
Jules shuts on 2026-12-31; Gemini CLI was folded into Antigravity; Terragon, Crystal and Vibe Kanban are gone; Gas
Town "burned down" on a model change. What carries across: git, files, CLAUDE.md / AGENTS.md, skills, agent
frontmatter, hooks, headless JSON.

## 3. Claude Code primitives foreman builds on
Agent view, worktrees, model and effort were checked against the docs on 2026-12-21 (Claude Code 2.1.354); the other
entries are as of 2.1.334.
- Model, first wins: `/model`, `--model`, `ANTHROPIC_MODEL`, the settings' `model`. Effort: `CLAUDE_CODE_EFFORT_LEVEL`,
  a level picked in the session, `--effort`, settings, the model's default
  ([model configuration](https://code.claude.com/docs/en/model-config)). A plugin's agent cannot set `hooks`,
  `mcpServers` or `permissionMode` ([subagents](https://code.claude.com/docs/en/sub-agents)).
- A background session keeps its model, effort and launch flags when its supervisor restarts it.
- Hooks: `SessionStart` (matchers startup, resume, clear, compact, fork) can inject context; `PreCompact` can block
  compaction or steer its summary; `Stop`, `SubagentStop`, `TaskCompleted` can block. Path rules and nested CLAUDE.md
  do not survive compaction ([hooks](https://code.claude.com/docs/en/hooks),
  [context window](https://code.claude.com/docs/en/context-window)).
- Agent view (research preview): `claude --bg`, `claude agents --json --all` (the supported interface for a
  supervising script), `claude logs|attach|stop|respawn`; dispatched sessions move into their own worktree before
  editing ([agent view](https://code.claude.com/docs/en/agent-view)).
- Worktrees: `--worktree`, `isolation: worktree`, `.worktreeinclude`; `${CLAUDE_PROJECT_DIR}` stays at the launch
  directory in a worktree session, so hooks must use the hook input's `cwd`
  ([worktrees](https://code.claude.com/docs/en/worktrees)).
- Cross-session messaging: `SendMessage` with `notify_when_idle`; plain text; never consent for a permission prompt.
- `--add-dir` does not load the added directory's CLAUDE.md unless `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`.
- The Agent SDK's local session functions (`list_sessions`, `get_session_messages`, `tag_session`) read transcripts
  from disk with no API key.
- Agent teams stay experimental (no worktree isolation, no in-process resume): not a foundation.
- Projects cloud threads skip `.claude/settings.json` hooks and cannot reach local tools: not the runtime for local
  repos, possibly later for cloud-friendly ones.

## 3b. Measured here (2026-12-19, Windows 11, Claude Code 2.1.334)
- `claude --bg` refuses an untrusted folder; trust does not reach a hand-made worktree folder. `--bg --worktree
  <name>` from a trusted checkout works: Claude makes `.claude/worktrees/<name>` on branch `worktree-<name>`.
- `--add-dir` refuses an untrusted folder too.
- A `--worktree` session cannot edit outside its worktree, `--add-dir` folders included. The worker did not work
  around the refusal through the shell, and asked instead.
- `env` from `--settings` reaches tools; hooks in a `--settings` file run (exec form, `command` + `args`).
- `claude agents --json --all` reports `status` (idle, ...) and `state` (done, blocked, ...) per session;
  `claude rm` refuses a worktree with unpushed commits unless given its `--discard-unpushed` token.
- In `claude -p`, `/compact` is sent as a prompt: PreCompact cannot be exercised headless.

## 3c. Measured here (2026-12-21, Linux, Claude Code 2.1.354)
`claude -p` with a worker's settings, against a local stand-in for the API that recorded each request. No background
session was run.
- `ANTHROPIC_MODEL` wins over the settings' `model`; `--model` wins over both.
- `CLAUDE_CODE_EFFORT_LEVEL` wins over `--effort`.
- A plugin agent's `model` and `effort` are honoured. Without `effort`, the reviewer ran at `medium`.
- `onFailure: "block"` in a `--settings` file refuses the call when the hook exits 1 or its program does not exist.
- A deny of `git push*` also refuses `cd . && git push`.
- A plugin agent with only Read, Grep and Glob (2026-12-22, print mode): in `auto` mode it reads files outside the
  session's folder; in `default` mode Glob and Grep there are refused without the owner's word. The reviewer's packet is
  in the workspace, the worker's worktree is not.

## 4. What was evaluated and not adopted
- **Graphify** (code knowledge graph): watch. No Unity asset indexing, its graphs never refresh in linked worktrees
  (issue #5130), `affected` takes a node rather than a diff, C# call-edge gaps, vendor-only evidence.
- **anthropics/rattle** (verified Rust-like language and proof assistant): skip. Linux only, research preview,
  unrelated to orchestration. Its rule "never pass by weakening the oracle" is adopted in CONSTRAINTS.md.
- **Agent teams, Projects, a full autonomous loop**: see section 3 and [architecture.md](architecture.md).

## 5. Reused patterns from github.com/anthropics
- `cwc-long-running-agents`: the evaluator agent (no Write/Edit; first token `PASS` / `NEEDS_WORK`), default-FAIL
  verification, `STEER.md` and `AGENT_STOP` files.
- `code-migration-kit-with-claude-code`: done means the output exists on disk; expensive commands denied.
- `code-modernization` plugin: batch circuit breaker; shared-failure detection across agents.
- `claudes-c-compiler`: one file per claimed task.
- `single-agent-loop-kit`: an agent must earn its context.
- `claude-plugins-official`: `session-report` (cost), `commit-commands` (`/clean_gone`), `pr-review-toolkit` and
  `code-review` (reviewer prompts, confidence ≥80).
