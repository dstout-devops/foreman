"""Landing a worker's branch: check it, open the PR, and close the task once it is merged.

foreman never merges. `check` is mechanical (branch, scope, tier, conflicts, the Report) and writes the reviewer its
packet. `verify` runs the tier's command itself and records the result; `open` refuses without a green one for the
commit it would push. The judgement (the reviewer agent) happens before `open`, in /foreman:land. `done` tells every
other in-flight task in the repo what landed, in its file and, if its worker is live, as a steer.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import dispatch, globs, hooks, ops, shell, tier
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
    tier: tier.TierResult | None = None
    findings: list[Finding] = field(default_factory=list)
    own: str = ""  # what the task's own commits are judged from: its `base`, else `base`
    tip: str = ""  # the commit that would land
    gate: str = ""  # the tier to verify: the change's, or the planned one if that is higher
    command: str | None = None  # that tier's command
    packet: Path | None = None  # what the reviewer is given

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
    own = c.own = task.meta.get("base") or c.base
    tip = c.tip = _git(repo, "rev-parse", branch).stdout.strip()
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
    c.gate = max(c.tier.tier, want or c.tier.tier, key=TIER_RANK.__getitem__)
    c.command = tier.command_for(repo, c.gate, own, branch)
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
        if record.get("commit") and record["commit"] != tip:
            add("warn", f"{branch} is at {tip[:10]}, but the Report was filed at {record['commit'][:10]}: its checks "
                        "did not run on what would land")
    c.packet = write_packet(ws, repo, c)
    return c


def write_packet(ws: Workspace, repo: Repo, c: Check) -> Path:
    """What the reviewer reads, so that it needs no shell: the Brief, the Validation, where the code is, and the diff
    in a file beside it. The Report is left out: the reviewer judges the change, not the worker's account of it."""
    rd = dispatch.run_dir(ws, c.task.id)
    rd.mkdir(parents=True, exist_ok=True)
    revs = f"{c.own}...{c.tip}"
    diff = subprocess.run(["git", "-C", str(repo.path), "-c", "core.quotepath=off", "diff", "--no-ext-diff",
                           "--no-color", revs], capture_output=True)
    if diff.returncode != 0:
        raise LandError(f"git diff {revs}: {diff.stderr.decode('utf-8', 'replace').strip()[:300]}")
    (rd / "review.diff").write_bytes(diff.stdout)
    files = _git(repo, "-c", "core.quotepath=off", "diff", "--no-ext-diff", "--name-status", revs, check=True).stdout
    where = c.task.meta.get("worktree")
    if where and Path(where).is_dir():
        code = f"`{where}`, the worker's worktree"
    else:
        code = (f"not checked out: the worker's worktree is gone, and `{repo.path.as_posix()}` is on another commit. "
                "Judge from the diff, and say what you could not check")
    lines = diff.stdout.count(b"\n")
    packet = rd / "review.md"
    packet.write_text(
        f"# Review: {c.task.meta.get('title', c.task.id)}\n\n"
        f"- The code after the change: {code}\n"
        f"- The diff: `{(rd / 'review.diff').as_posix()}` ({lines} lines)\n"
        f"- Commit: {c.tip}, against {c.own}\n\n"
        f"## Brief\n{c.task.sections.get('Brief', '').strip()}\n\n"
        f"## Validation\n{c.task.sections.get('Validation', '').strip()}\n\n"
        f"## Files changed\n```\n{files.rstrip()}\n```\n", encoding="utf-8", newline="\n")
    return packet


VERIFIED = ("verified_commit", "verified_command", "verified_exit", "verified_seconds", "verified_at")


def unverified(c: Check) -> str | None:
    """Why the branch's last commit is not shown to pass its tier's command, or None."""
    meta = c.task.meta
    if not c.command:
        return f"no command is configured for tier {c.gate!r}"
    if not meta.get("verified_commit"):
        return "its check has not been run"
    if meta["verified_commit"] != c.tip:
        return f"its check ran at {meta['verified_commit'][:10]}, and the branch is now at {c.tip[:10]}"
    if meta.get("verified_command") != c.command:
        return f"its check ran `{meta.get('verified_command')}`, and tier {c.gate!r} is now `{c.command}`"
    if meta.get("verified_exit") != 0:
        return f"its check failed (exit {meta.get('verified_exit')})"
    return None


def verify(ws: Workspace, task_id: str, fetch: bool = True) -> tuple[Check, Path]:
    """Run the tier's command in the worker's worktree and record on the task what it did, for the branch's last
    commit. Returns the check, its task as now recorded, and the log."""
    c = check(ws, task_id, fetch)
    task, branch = c.task, c.task.meta.get("branch")
    if not c.ok:
        raise LandError("land check fails:\n" + "\n".join(f"  {f}" for f in c.findings if f.level == "error"))
    if not c.command:
        raise LandError(f"no command is configured for tier {c.gate!r}: set it in [tiers.commands] of {task.repo}")
    repo = ws.repos[task.repo]
    where = Path(task.meta.get("worktree") or "")

    def head() -> str:
        out = subprocess.run(["git", "-C", str(where), "rev-parse", "--show-prefix", "HEAD"], capture_output=True,
                             text=True, encoding="utf-8")
        prefix, _, sha = out.stdout.partition("\n")
        return sha.strip() if out.returncode == 0 and not prefix else ""
    if not task.meta.get("worktree") or not where.is_dir() or not head():
        raise LandError(f"the worktree {task.meta.get('worktree')!r} is gone: `git -C {repo.path.as_posix()} worktree "
                        f"add <folder> {branch}` makes one, and `foreman task set {task.id} --set worktree=<folder>` records it")
    if head() != c.tip:
        raise LandError(f"{where} is at {head()[:10]}, not at {branch}'s last commit {c.tip[:10]}")
    log = dispatch.run_dir(ws, task.id) / "verify.log"
    code, seconds = shell.run(c.command, where, log)
    # The worker or a hook may have written to the task, or committed, while the command ran.
    task = c.task = _load(ws, task_id)
    for key in VERIFIED:
        task.meta.pop(key, None)
    left, moved = _uncommitted(task), head() != c.tip
    if not left and not moved:
        task.meta.update(zip(VERIFIED, (c.tip, c.command, code, round(seconds), ops.now_iso())))
    task.meta["updated"] = ops.now_iso()
    write(task)
    if moved:
        raise LandError(f"{branch} moved while its check ran (exit {code}, log: {log}): run it again once the worker has finished")
    if left:
        raise LandError(f"the check (exit {code}, log: {log}) left files changed or new in {where}: "
                        f"{', '.join(left[:10])}: what it ran on is not what would land. Have the worker commit, "
                        "ignore or remove them")
    return c, log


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


def open_pr(ws: Workspace, task_id: str, body: str | None = None, runner=subprocess.run,
            waive: str | None = None) -> str:
    """Push the branch and open a PR (landing modes pr and pr-owner-merges). Returns the PR URL. `waive` is why it may
    open without a green `verify`; the PR says so."""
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
    gap = unverified(c)
    if gap and not waive:
        raise LandError(f"not verified: {gap}. Run `foreman land verify {task_id}`; if it cannot run on this machine, "
                        "`--unverified \"<why>\"` opens the PR and says so in it")
    if gap:
        proof = f"Not verified by foreman ({gap}): {waive}"
    else:
        proof = f"Verified by foreman: `{c.command}` passed at {c.tip[:10]} in {task.meta['verified_seconds']} s"
    branch = task.meta["branch"]
    push = runner(["git", "-C", str(repo.path), "push", "-u", "origin", branch], capture_output=True, text=True)
    if push.returncode != 0:
        raise LandError(f"push failed: {push.stderr.strip()[:400]}")
    body = body or (f"foreman task `{task.id}`: {task.meta.get('title', '')}\n\n## Report\n\n"
                    f"{task.sections.get('Report', '').strip()}\n\nTier: {c.gate}\n\n{proof}")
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
