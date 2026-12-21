"""Landing a worker's branch: check it, open the PR, and close the task once it is merged.

foreman never merges. `check` is mechanical (branch, scope, tier, conflicts, report evidence); the judgement (the
reviewer and evidence-checker agents) happens between `check` and `open` in /foreman:land. `done` tells every other
in-flight task in the repo what landed, in its file and, if its worker is live, as a steer.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import dispatch, globs, hooks, ops, tier
from .config import Repo, Workspace
from .ledger import Finding
from .tasks import IN_FLIGHT, Task, parse, split_sections, write

TIER_RANK = tier.RANK


class LandError(Exception):
    pass


@dataclass
class Check:
    task: Task
    base: str
    paths: list[str] = field(default_factory=list)
    tier: tier.Result | None = None
    findings: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(f.level == "error" for f in self.findings)


def _git(repo: Repo, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    out = subprocess.run(["git", "-C", str(repo.path), *args], capture_output=True, text=True, encoding="utf-8")
    if check and out.returncode != 0:
        raise LandError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out


def _has_remote(repo: Repo) -> bool:
    return not repo.data.get("local_only") and bool(_git(repo, "remote").stdout.strip())


def base_ref(repo: Repo, fetch: bool = True) -> str:
    if _has_remote(repo):
        if fetch:
            _git(repo, "fetch", "-q", "origin", repo.default_branch)
        if _git(repo, "rev-parse", "--verify", "-q", f"origin/{repo.default_branch}").returncode == 0:
            return f"origin/{repo.default_branch}"
    return repo.default_branch


def _load(ws: Workspace, task_id: str) -> Task:
    path = ws.ledger_path("tasks") / f"{task_id}.md"
    if not path.is_file():
        raise LandError(f"no task {task_id!r}")
    return parse(path)


def _uncommitted(task: Task) -> list[str]:
    """Files the worker changed or made and did not commit; none if its worktree is gone."""
    where = task.meta.get("worktree")
    if not where or not Path(where).is_dir():
        return []

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", where, *args], capture_output=True, text=True, encoding="utf-8")
    top = git("rev-parse", "--show-prefix")
    if top.returncode != 0 or top.stdout.strip():
        return []  # a leftover folder, no worktree: git would answer for the checkout around it
    out = git("-c", "core.quotepath=off", "status", "--porcelain")
    if out.returncode != 0:
        raise LandError(f"git status in {where}: {out.stderr.strip()[:300]}")
    return [line[3:] for line in out.stdout.splitlines() if line.strip()]


def check(ws: Workspace, task_id: str, fetch: bool = True) -> Check:
    task = _load(ws, task_id)
    repo = ws.repos.get(task.repo)
    if repo is None:
        raise LandError(f"unknown repo {task.repo!r}")
    c = Check(task=task, base=base_ref(repo, fetch))
    add = lambda level, msg: c.findings.append(Finding(level, task.id, msg))  # noqa: E731
    if task.status not in ("working", "review", "landing"):
        add("error", f"status is {task.status!r}: land checks working, review or landing tasks")
    branch = task.meta.get("branch")
    if not branch or _git(repo, "rev-parse", "--verify", "-q", branch).returncode != 0:
        add("error", f"branch {branch!r} does not exist in {repo.path}")
        return c
    # A task with a `base` is judged on its own commits; what the base adds lands with it, so say so.
    own = task.meta.get("base") or c.base
    if own != c.base:
        if _git(repo, "rev-parse", "--verify", "-q", own).returncode != 0:
            add("error", f"base {own!r} does not exist in {repo.path}")
            return c
        carried = _git(repo, "rev-list", "--count", f"{c.base}..{own}").stdout.strip()
        if carried not in ("", "0"):
            add("warn", f"{branch} also carries {carried} commit(s) of its base {own} that are not on {c.base}: "
                        "they land with it unless the base lands first")
    ahead = _git(repo, "rev-list", "--count", f"{own}..{branch}").stdout.strip()
    if ahead in ("", "0"):
        add("error", f"{branch} has no commits beyond {own}")
    c.paths, _, _ = tier.changed_paths(repo, f"{own}...{branch}")
    outside = [p for p in c.paths if not globs.match_any(task.writes, p)]
    for p in outside[:20]:
        add("error", f"changed {p}, outside writes ({', '.join(task.writes)})")
    c.tier = tier.classify(repo, c.paths, own, branch)
    want = task.meta.get("tier")
    if want and TIER_RANK[c.tier.tier] > TIER_RANK[want]:
        add("warn", f"the change needs tier {c.tier.tier!r}, above the planned {want!r}")
    if c.tier.tier == "full":
        add("warn", "tier full before merge (an escalation path changed): run it, it is not batched")
    for w in c.tier.warnings:
        add("warn", w)
    merge = _git(repo, "merge-tree", "--write-tree", "--name-only", c.base, branch)
    if merge.returncode == 1:
        files = [line for line in merge.stdout.splitlines()[1:] if line and not line.startswith("Auto-merging")]
        add("error", f"conflicts with {c.base}: {', '.join(files[:10]) or 'see git merge-tree'}: dispatch another "
                     f"round (`--again`) whose Brief says to merge {c.base} and resolve them")
    elif merge.returncode not in (0, 1):
        add("warn", f"could not test for conflicts: {merge.stderr.strip()[:200]}")
    left = _uncommitted(task)
    if left:
        more = f" and {len(left) - 10} more" if len(left) > 10 else ""
        add("error", f"not committed in {task.meta['worktree']}: {', '.join(left[:10])}{more}: these would not land. "
                     f"Have the worker commit or remove them (`claude attach {task.meta.get('writer', '?')}`)")
    report = task.sections.get("Report", "").strip()
    rd = dispatch.run_dir(ws, task.id)
    filed, record = hooks.has_report(task, rd), hooks.read_record(rd) or {}
    if not hooks.is_report(report):
        add("error", "the Report section is empty: the worker filed none")
    elif filed is False:
        add("error", "the Report is an earlier round's: this round's worker filed none")
    else:
        if filed is None:
            add("warn", f"cannot tell whether the Report is from round {task.meta.get('round')}: check before trusting it")
        if "`" not in report:
            add("warn", "the Report names no check command: ask for evidence before trusting it")
        tip = _git(repo, "rev-parse", branch).stdout.strip()
        if record.get("commit") and record["commit"] != tip:
            add("warn", f"{branch} is at {tip[:10]}, but the Report was filed at {record['commit'][:10]}: its checks "
                        "did not run on what would land")
    return c


def mark_review(ws: Workspace, task_id: str) -> Task:
    task = _load(ws, task_id)
    if task.status == "working":
        task, _ = ops.set_task(ws, task_id, "review")
    return task


VERDICTS = ("PASS", "NEEDS_WORK")


def record_review(ws: Workspace, task_id: str, verdict: str) -> str:
    """Note a reviewer's verdict on the task beside the model and effort that did the work, so that profiles can be
    tuned by what passed. Returns the line."""
    if verdict not in VERDICTS:
        raise LandError(f"verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
    task = _load(ws, task_id)
    if task.status not in ("working", "review", "landing", "blocked"):
        raise LandError(f"status is {task.status!r}: there is no worker's branch to judge")
    line = (f"round {task.meta.get('round') or 1}: {verdict}; model {task.meta.get('model', '?')}, effort "
            f"{task.meta.get('effort', '?')}, claude {task.meta.get('claude_version', '?')}")
    task.meta["reviews"] = [*task.meta.get("reviews", []), line]
    task.meta["updated"] = ops.now_iso()
    write(task)
    return line


def open_pr(ws: Workspace, task_id: str, body: str | None = None, runner=subprocess.run) -> str:
    """Push the branch and open a PR (landing modes pr and pr-owner-merges). Returns the PR URL."""
    task = _load(ws, task_id)
    repo = ws.repos[task.repo]
    mode = repo.data.get("landing") or ws.data.get("landing", "pr-owner-merges")
    if mode == "local-merge" or not _has_remote(repo):
        raise LandError(f"{task.repo} lands by local merge (mode {mode!r}, remote: {_has_remote(repo)}): the owner "
                        f"merges {task.meta.get('branch')} into {repo.default_branch}; then `foreman land done`")
    if task.status not in ("review", "landing"):
        raise LandError(f"status is {task.status!r}: run `foreman land check {task_id}` and review it first")
    c = check(ws, task_id)
    if not c.ok:
        raise LandError("land check fails:\n" + "\n".join(f"  {f}" for f in c.findings if f.level == "error"))
    branch = task.meta["branch"]
    push = runner(["git", "-C", str(repo.path), "push", "-u", "origin", branch], capture_output=True, text=True)
    if push.returncode != 0:
        raise LandError(f"push failed: {push.stderr.strip()[:400]}")
    body = body or (f"foreman task `{task.id}`: {task.meta.get('title', '')}\n\n## Report\n\n"
                    f"{task.sections.get('Report', '').strip()}\n\nTier: {c.tier.tier}"
                    + (f" (`{c.tier.command}`)" if c.tier.command else ""))
    pr = runner(["gh", "pr", "create", "--head", branch, "--base", repo.default_branch,
                 "--title", task.meta.get("title", task.id), "--body", body],
                cwd=repo.path, capture_output=True, text=True)
    if pr.returncode != 0:
        raise LandError(f"gh pr create failed: {pr.stderr.strip()[:400]}")
    url = pr.stdout.strip().splitlines()[-1]
    ops.set_task(ws, task_id, "landing", {"pr": url})
    return url


def is_merged(ws: Workspace, task: Task, runner=subprocess.run) -> bool:
    repo = ws.repos[task.repo]
    if task.meta.get("pr") and _has_remote(repo):
        out = runner(["gh", "pr", "view", task.meta["pr"], "--json", "state", "-q", ".state"],
                     cwd=repo.path, capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout.strip() == "MERGED"
    base = base_ref(repo)
    branch = task.meta.get("branch", "")
    return _git(repo, "merge-base", "--is-ancestor", branch, base).returncode == 0


def _append_section(task: Task, section: str, line: str) -> None:
    body = task.body.replace("\r\n", "\n")
    head = f"\n## {section}"
    if head not in body:
        body = body.rstrip("\n") + f"\n{head}\n"
    start = body.index(head) + len(head)
    nxt = body.find("\n## ", start)
    end = len(body) if nxt < 0 else nxt
    chunk = body[start:end].rstrip("\n")
    chunk = "\n".join(x for x in chunk.split("\n") if not x.startswith("(Written by landing"))
    task.body = body[:start] + chunk.rstrip("\n") + f"\n{line}\n" + body[end:]
    task.sections = split_sections(task.body)


def done(ws: Workspace, task_id: str, force: bool = False, runner=subprocess.run) -> list[str]:
    """Close a merged task and tell its in-flight siblings. Returns the ids told."""
    task = _load(ws, task_id)
    if task.status == "done":
        raise LandError(f"{task_id} is already done: nothing to land")
    if task.status != "landing" and not force:
        raise LandError(f"status is {task.status!r}, not 'landing': run `foreman land open {task_id}` first "
                        "(or --force)")
    if not force and not is_merged(ws, task, runner):
        raise LandError(f"{task.meta.get('branch')} is not merged into {ws.repos[task.repo].default_branch} yet")
    ops.set_task(ws, task_id, "done", force=force)
    task = _load(ws, task_id)
    repo = ws.repos[task.repo]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    note = (f"- {stamp} `{task.id}` landed: {task.meta.get('title', '')} (writes {', '.join(task.writes)}). "
            "Re-check anything you share with it.")
    told = []
    for path in sorted(ws.ledger_path("tasks").glob("*.md")):
        other = parse(path)
        if other.id == task.id or other.repo != task.repo or other.status not in IN_FLIGHT:
            continue
        _append_section(other, "Landed meanwhile", note)
        write(other)
        if other.status in ("claimed", "working"):
            dispatch.steer(ws, other.id, f"Landed meanwhile in {task.repo}: {note[2:]} Do not rebase or merge "
                           "it in: if your branch turns out to conflict, a later round settles that.")
        told.append(other.id)
    return told
