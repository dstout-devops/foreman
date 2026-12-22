"""Dispatch a ready task to a worker: check it may start, render the worker's settings, claim it in the ledger,
and start a background Claude Code session that creates its own worktree of the repo.

Measured on Windows with Claude Code 2.1.334: a background session needs a trusted folder, and trust does not reach
a worktree folder made by hand, so the worker is started from the repo's main checkout with `--worktree <name>`
(Claude makes `<repo>/.claude/worktrees/<name>` on branch `worktree-<name>`). `--add-dir` also needs the folder
trusted: the workspace is trusted once when the owner first opens a coordinator there.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import hooks, ledger, ops, perms
from .config import Workspace
from .tasks import Task, parse, write

DEFAULT_LEASE_H = 8
DEFAULT_MAX_H = 8
# What a claim writes to the task, and what is taken back when the worker never starts.
CLAIM_KEYS = ("writer", "lease_until", "branch", "worktree", "started", "model", "effort", "claude_version")
BACKGROUNDED = re.compile(r"backgrounded\s*\S\s*([0-9a-f]{6,})", re.I)

PROMPT = """\
You are a foreman worker. Your whole assignment is the task file {task_file} (task `{task_id}`, repo `{repo}`).
Read it; do not edit it (it belongs to the coordinator).

1. Do what its Brief says, in this worktree only, changing only paths matching its `writes`: {writes}.
2. Follow this repo's own CLAUDE.md and rules. Satisfy every item under Validation, and run the check for the tier
   it names ({tier_hint}). Never pass by weakening a test, a gate or a threshold.
3. Commit on your branch with clear messages. Never push, rebase or delete branches, and merge another branch into
   yours only if the Brief says to.
4. End with your Report as your final message: a line reading `REPORT`, then branch and commits; the exact check
   commands you ran (in backticks) and their results; decisions you made; anything a sibling task should know;
   questions for the owner. A foreman hook files it into the task file.

If the coordinator steers you, you will see it after a tool call or when you try to end; follow it. If you are told to
stop, end at once with `REPORT` and where you got to."""


class DispatchError(Exception):
    pass


@dataclass
class Plan:
    task: Task
    profile: str
    settings: dict
    settings_path: Path
    session_name: str
    worktree_name: str
    branch: str
    worktree: Path
    lease_until: str
    argv: list[str]
    prompt: str
    model: str = ""
    effort: str = ""
    findings: list[ledger.Finding] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"task": self.task.id, "profile": self.profile, "settings_path": str(self.settings_path),
                "session_name": self.session_name, "branch": self.branch, "worktree": str(self.worktree),
                "lease_until": self.lease_until, "model": self.model, "effort": self.effort, "argv": self.argv, "settings": self.settings}


def run_dir(ws: Workspace, task_id: str) -> Path:
    return ws.root / ".foreman" / "run" / task_id


def _iso(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


AGAIN_FROM = ("blocked", "working", "review")


def _branch_exists(ws: Workspace, task: Task, branch: str) -> bool:
    out = subprocess.run(["git", "-C", str(ws.repos[task.repo].path), "rev-parse", "--verify", "-q",
                          f"refs/heads/{branch}"], capture_output=True, text=True)
    return out.returncode == 0


def next_round(task: Task) -> int:
    return int(task.meta.get("round") or 1) + 1


def check(ws: Workspace, task: Task, again: bool = False) -> list[ledger.Finding]:
    """Lint the ledger as if this task were claimed: caps, overlapping writes, resources, dependencies."""
    problems: list[ledger.Finding] = []
    if again:
        prev = task.meta.get("branch")
        if task.status not in AGAIN_FROM:
            problems.append(ledger.Finding("error", task.id, f"status is {task.status!r}; --again continues a "
                                           f"{', '.join(AGAIN_FROM)} task whose worker has ended"))
        if not prev:
            problems.append(ledger.Finding("error", task.id, "no `branch` to continue from: dispatch it normally"))
        elif task.repo in ws.repos and not _branch_exists(ws, task, prev):
            problems.append(ledger.Finding("error", task.id, f"branch {prev!r} does not exist in {task.repo}"))
    elif task.status != "ready":
        problems.append(ledger.Finding("error", task.id, f"status is {task.status!r}; only ready tasks dispatch"))
    if not task.writes:
        problems.append(ledger.Finding("error", task.id, "no `writes`: say which paths the worker may change"))
    base = task.meta.get("base")
    if base and task.repo in ws.repos:
        found = subprocess.run(["git", "-C", str(ws.repos[task.repo].path), "rev-parse", "--verify", "-q",
                                f"{base}^{{commit}}"], capture_output=True, text=True)
        if found.returncode != 0:
            problems.append(ledger.Finding("error", task.id, f"base {base!r} is not a commit in {task.repo}"))
    tasks, _ = ledger.lint(ws)
    by_id = {t.id: t for t in tasks}
    for dep in [] if again else task.meta.get("depends_on", []):
        if dep in by_id and by_id[dep].status != "done":
            problems.append(ledger.Finding("error", task.id, f"dependency {dep!r} is {by_id[dep].status!r}"))
    hypo = []
    for t in tasks:
        if t.id == task.id:
            t = copy.deepcopy(t)
            t.meta.update(status="claimed", writer="(dispatch)")
        hypo.append(t)
    before = {str(f) for f in ledger._concurrency(ws, tasks)}
    problems += [f for f in ledger._concurrency(ws, hypo) if f.level == "error" and str(f) not in before]
    return problems


def plan(ws: Workspace, task_id: str, now: datetime | None = None, again: bool = False) -> Plan:
    path = ws.ledger_path("tasks") / f"{task_id}.md"
    if not path.is_file():
        raise DispatchError(f"no task {task_id!r} at {path}")
    task = parse(path)
    if task.repo not in ws.repos:
        raise DispatchError(f"unknown repo {task.repo!r}")
    repo = ws.repos[task.repo]
    profile = task.meta.get("profile") or repo.data.get("profile") or ws.default_profile
    prof = ws.resolved_profile(profile)
    settings = perms.worker_settings(ws, task.repo, profile, task.id)
    settings["env"]["FOREMAN_RUN_DIR"] = str(run_dir(ws, task.id))
    base = task.meta.get("base")
    # --again: the next round's worktree and branch are cut from the previous round's branch, so its work carries
    # over; the task's own `base` stays what scope and tier are judged from at landing.
    prev = task.meta.get("branch") if again else None
    wt_name = f"{task.id}-r{next_round(task)}" if again else task.id
    settings["hooks"] = hooks.worker_hooks(sys.executable, ws.root, task.id, prof.get("hooks", []), prev or base,
                                           path)
    # Branch from the remote default branch whatever the owner's own setting is (Claude Code's default, "fresh");
    # repos with no remote fall back to the main checkout's HEAD. A task's `base` overrides it through the
    # WorktreeCreate hook above, since baseRef takes no branch name.
    settings["worktree"] = {"baseRef": "fresh"}
    cfg = ws.data.get("dispatch", {})
    now = now or datetime.now(timezone.utc)
    lease = _iso(now + timedelta(hours=cfg.get("lease_hours", DEFAULT_LEASE_H)))
    name = f"foreman-{task.id}"
    settings_path = run_dir(ws, task.id) / "settings.json"

    tier_hint = task.meta.get("tier")
    if tier_hint and tier_hint in repo.tiers.get("commands", {}):
        tier_hint = f"{tier_hint}: `{repo.tiers['commands'][tier_hint]}`"
    elif not tier_hint:
        tier_hint = f"run `foreman tier {task.repo}` in the workspace if unsure; default {repo.tiers.get('unknown', 'fast')}"
    prompt = PROMPT.format(task_file=path.as_posix(), task_id=task.id, repo=task.repo,
                           writes=", ".join(task.writes) or "(none)", tier_hint=tier_hint)
    if prev:
        prompt += (f"\n\nThis is round {next_round(task)} of the task. Your branch starts from `{prev}`, the previous "
                   "round's branch, so its commits are already here: read the task's Report (what that round built "
                   "and decided) and its Brief (what is left to fix), and commit on top.")
    elif base:
        prompt += (f"\n\nYour branch starts from `{base}`, not the default branch: work from there and do not merge "
                   "or rebase onto the default branch; landing brings it up to date.")

    argv = [cfg.get("claude", "claude"), "--bg", "--name", name, "--worktree", wt_name,
            "--settings", str(settings_path)]
    if cfg.get("add_workspace_dir", True):
        argv += ["--add-dir", str(ws.root)]
    if cfg.get("plugin_dir"):
        argv += ["--plugin-dir", cfg["plugin_dir"]]
    # As a flag: ANTHROPIC_MODEL would win over the settings' `model`. Nothing wins over CLAUDE_CODE_EFFORT_LEVEL, so
    # `foreman doctor` warns about that one.
    if prof.get("model"):
        argv += ["--model", prof["model"]]
    if prof.get("fallback_model"):
        argv += ["--fallback-model", prof["fallback_model"]]
    if prof.get("effort"):
        argv += ["--effort", prof["effort"]]
    if prof.get("permission_mode"):
        argv += ["--permission-mode", prof["permission_mode"]]
    for d in prof.get("add_dirs", []):
        argv += ["--add-dir", d]
    if prof.get("allowed_tools"):
        argv += ["--allowedTools", ",".join(prof["allowed_tools"])]
    if prof.get("disallowed_tools"):
        argv += ["--disallowedTools", ",".join(prof["disallowed_tools"])]
    argv.append(prompt)

    p = Plan(task=task, profile=profile, settings=settings, settings_path=settings_path, session_name=name,
             worktree_name=wt_name, branch=f"worktree-{wt_name}",
             worktree=repo.path / ".claude" / "worktrees" / wt_name, lease_until=lease, argv=argv, prompt=prompt,
             model=prof.get("model", ""), effort=prof.get("effort", ""))
    p.findings = check(ws, task, again)
    return p


def claude_version(exe: str) -> str:
    """Claude Code's version, or "" if it does not say. With it, an alias such as `opus` names one model."""
    try:
        out = subprocess.run([shutil.which(exe) or exe, "--version"], capture_output=True, text=True,
                             encoding="utf-8", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.match(r"\s*(\d+\.\d+\.\d+)", out.stdout or "")
    return m.group(1) if m and out.returncode == 0 else ""


def _launch(argv: list[str], cwd: Path) -> str:
    exe = shutil.which(argv[0]) or argv[0]
    out = subprocess.run([exe, *argv[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    text = (out.stdout or "") + (out.stderr or "")
    m = BACKGROUNDED.search(text)
    if out.returncode != 0 or not m:
        raise DispatchError(f"claude did not start a background session (exit {out.returncode}): {text.strip()[:600]}")
    return m.group(1)


def _previous_worker_live(task: Task, agents: list[dict] | None) -> str | None:
    """The name of the task's previous worker if Claude still lists it as running; None if it has ended."""
    from . import reconcile
    if agents is None:
        try:
            agents = reconcile.list_agents()
        except Exception as e:  # noqa: BLE001 - any failure means we cannot tell
            raise DispatchError(f"cannot tell whether the previous worker has ended ({e}); stop it first") from e
    agent = reconcile._agent_for(task, agents)
    if agent is not None and reconcile._state(agent) not in reconcile.DONE:
        return str(agent.get("name") or agent.get("id"))
    return None


def dispatch(ws: Workspace, task_id: str, launch=_launch, commit: bool = True,
             now: datetime | None = None, again: bool = False, agents: list[dict] | None = None) -> Plan:
    p = plan(ws, task_id, now, again)
    errors = [f for f in p.findings if f.level == "error"]
    if errors:
        raise DispatchError("cannot dispatch:\n" + "\n".join(f"  {f}" for f in errors))
    prev = p.task.meta.get("branch") if again else None
    if again:
        live = _previous_worker_live(p.task, agents)
        if live:
            raise DispatchError(f"the previous worker {live} is still running: steer it, or "
                                f"`foreman stop {task_id}` and wait for it to end")
    if p.worktree.exists():
        raise DispatchError(f"{p.worktree} already exists: a worktree with this task's name is in use")
    repo_path = ws.repos[p.task.repo].path
    exists = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "--verify", "-q", f"refs/heads/{p.branch}"],
                            capture_output=True, text=True)
    if exists.returncode == 0:
        # Claude Code reuses the name and overwrites worktree-<name> without checking for unmerged commits.
        raise DispatchError(f"branch {p.branch} already exists in {repo_path}: land or remove it first, or give "
                            "the task a new id")
    rd = run_dir(ws, task_id)
    rd.mkdir(parents=True, exist_ok=True)
    for stale in ("AGENT_STOP", "STEER.md", hooks.RECORD):
        (rd / stale).unlink(missing_ok=True)
    p.settings_path.write_text(json.dumps(p.settings, indent=2) + "\n", encoding="utf-8", newline="\n")

    stamp = _iso(now or datetime.now(timezone.utc))
    task = p.task
    restore = {k: task.meta.get(k) for k in ("status", *CLAIM_KEYS, "session", "blocked_on", "round",
                                              "previous_branches")}
    if again:
        task.meta.update(round=next_round(task), previous_branches=[*task.meta.get("previous_branches", []), prev])
        task.meta.pop("blocked_on", None)
        task.meta.pop("session", None)
    task.meta.update(status="claimed", writer=p.session_name, lease_until=p.lease_until, branch=p.branch,
                     worktree=p.worktree.as_posix(), started=stamp, updated=stamp)
    for k, v in (("model", p.model), ("effort", p.effort), ("claude_version", claude_version(p.argv[0]))):
        task.meta.pop(k, None)  # an earlier round's
        if v:
            task.meta[k] = v
    write(task)
    if commit and ops.is_git(ws):
        ops.commit(ws, f"dispatch: claim {task_id}")
    try:
        session = launch(p.argv, ws.repos[task.repo].path)
    except Exception:
        task = parse(task.path)
        if again:
            for k, v in restore.items():
                if v is None:
                    task.meta.pop(k, None)
                else:
                    task.meta[k] = v
            task.meta["updated"] = stamp
        else:
            for k in CLAIM_KEYS:
                task.meta.pop(k, None)
            task.meta.update(status="ready", updated=stamp)
        write(task)
        if commit and ops.is_git(ws):
            ops.commit(ws, f"dispatch: {task_id} failed to start; back to {task.meta['status']}")
        raise
    task = parse(task.path)
    task.meta.update(status="working", session=session, updated=stamp)
    write(task)
    if commit and ops.is_git(ws):
        ops.commit(ws, f"dispatch: {task_id} working in session {session}")
    p.task = task
    return p


def steer(ws: Workspace, task_id: str, message: str) -> Path:
    rd = run_dir(ws, task_id)
    rd.mkdir(parents=True, exist_ok=True)
    path = rd / "STEER.md"
    prior = path.read_text(encoding="utf-8").rstrip() + "\n\n" if path.is_file() else ""
    path.write_text(prior + message.strip() + "\n", encoding="utf-8", newline="\n")
    return path


def stop(ws: Workspace, task_id: str, reason: str) -> Path:
    rd = run_dir(ws, task_id)
    rd.mkdir(parents=True, exist_ok=True)
    path = rd / "AGENT_STOP"
    path.write_text(reason.strip() + "\n", encoding="utf-8", newline="\n")
    return path
