"""The full tier, after merge: run a repo's whole suite in a dedicated checkout of its default branch, record the
result in the ledger (`runs/<repo>.toml`), and turn a red run into a bisect.

Before-merge tiers keep the loop fast; the full tier catches what they miss, per batch of merges or per age, as
Google runs slow tests post-submit with batching and bisection. The checkout is foreman's own (never a worker's or
the owner's), so checking out commits there disturbs nobody.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ledger, ops
from .config import Repo, Workspace
from .tasks import Task, _toml_value, write

TASK_BODY = """
## Brief
The full tier went red on `{repo}` at `{bad}` (last green: `{good}`). {culprit}
Find the cause and fix it on a branch, or, if a test is wrong, say so in the Report for the owner to decide. Never
make it pass by weakening a test, a gate or a threshold.

Log: `{log}`

## Validation
- [ ] V1: `{command}` passes at the fix's branch
Tier that proves them: full

## Report
(Written by the worker, nothing else in this file. Branch, commits, files changed; evidence: the exact check
command that ran and its result; decisions made; discoveries a sibling task should know; open questions for the owner.)

## Landed meanwhile
(Written by landing: other tasks in this repo that landed while this one was in flight. Re-read before finishing.)
"""


# git writes "<sha> is the first bad commit" (older) or "... first 'bad' commit" (2.4x+).
FIRST_BAD = re.compile(r"^([0-9a-f]{7,40}) is the first '?bad'? commit", re.M)


class FullError(Exception):
    pass


@dataclass
class Run:
    repo: str
    sha: str
    green: bool
    seconds: float
    log: Path
    task: str | None = None
    culprit: str | None = None


def _iso(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def runs_path(ws: Workspace, repo: str) -> Path:
    return ws.ledger_path("runs") / f"{repo}.toml"


def read_state(ws: Workspace, repo: str) -> dict:
    import tomllib
    p = runs_path(ws, repo)
    return tomllib.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def write_state(ws: Workspace, repo: str, state: dict) -> Path:
    p = runs_path(ws, repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Written by `foreman full`: the full tier's last runs for this repo."]
    lines += [f"{k} = {_toml_value(state[k])}" for k in sorted(state)]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return p


def config(repo: Repo) -> dict:
    full = dict(repo.data.get("full", {}))
    full.setdefault("command", repo.tiers.get("commands", {}).get("full"))
    if not full.get("command"):
        raise FullError(f"{repo.name}: no full command ([full] command or [tiers.commands] full)")
    if not full.get("checkout"):
        raise FullError(f"{repo.name}: no [full] checkout: a dedicated checkout path for full runs")
    return full


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8")
    if check and out.returncode != 0:
        raise FullError(f"git {' '.join(args)} in {cwd}: {out.stderr.strip()}")
    return out.stdout.strip()


def _has_remote(repo: Repo) -> bool:
    return not repo.data.get("local_only") and bool(_git(repo.path, "remote", check=False))


def target(repo: Repo, ref: str | None = None) -> str:
    """The commit to test: `ref`, else the default branch (from origin when there is a remote)."""
    if ref:
        return _git(repo.path, "rev-parse", ref)
    if _has_remote(repo):
        _git(repo.path, "fetch", "-q", "origin", repo.default_branch)
        return _git(repo.path, "rev-parse", f"origin/{repo.default_branch}")
    return _git(repo.path, "rev-parse", repo.default_branch)


def ensure_checkout(repo: Repo, checkout: Path, create: bool) -> None:
    if checkout.is_dir():
        top = _git(checkout, "rev-parse", "--show-toplevel", check=False)
        if not top or Path(top).resolve() != checkout.resolve():
            raise FullError(f"{checkout} exists but is not a checkout of its own")
        if _git(checkout, "status", "--porcelain", "--untracked-files=no"):
            raise FullError(f"{checkout} has local changes: it must stay foreman's clean full-run checkout")
        return
    if not create:
        raise FullError(f"{checkout} does not exist: pass --create to add it as a worktree of {repo.path}")
    _git(repo.path, "worktree", "add", "--detach", str(checkout), repo.default_branch)


def _run_command(command: str, cwd: Path, log: Path) -> tuple[bool, float]:
    log.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(command, shell=True, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT)
    return proc.returncode == 0, time.monotonic() - start


def due(ws: Workspace, repo_name: str, now: datetime | None = None) -> str | None:
    """Why a full run is due on the default branch, or None. Uses only local refs (no fetch)."""
    repo = ws.repos[repo_name]
    if not (repo.data.get("full") or {}).get("checkout"):
        return None
    now = now or datetime.now(timezone.utc)
    cfg = {**ws.data.get("full_runs", {}), **repo.data.get("full", {})}
    state = read_state(ws, repo_name)
    ref = f"origin/{repo.default_branch}" if _has_remote(repo) else repo.default_branch
    head = _git(repo.path, "rev-parse", "--verify", "-q", ref, check=False)
    if not head:
        return None
    last = state.get("last_run_sha")
    if not last:
        return "never run"
    if head.startswith(last) or last.startswith(head):
        return None
    merges = _git(repo.path, "rev-list", "--count", "--first-parent", f"{last}..{head}", check=False)
    if merges.isdigit() and int(merges) >= cfg.get("every_merges", 5):
        return f"{merges} merges since the last run"
    at = ledger._parse_time(state.get("last_run_at", ""))
    if at and now - at > timedelta(hours=cfg.get("max_age_h", 24)):
        return f"last run {int((now - at).total_seconds() // 3600)} h ago, with new commits since"
    return None


def bisect(repo: Repo, checkout: Path, command: str, bad: str, good: str) -> str | None:
    """`git bisect run` in the full checkout. Returns the first bad commit, or None if bisect could not tell."""
    runner = [sys.executable, "-c",
              "import subprocess,sys; sys.exit(0 if subprocess.call(sys.argv[1], shell=True) == 0 else 1)", command]
    try:
        _git(checkout, "bisect", "start", bad, good)
        out = subprocess.run(["git", "-C", str(checkout), "bisect", "run", *runner],
                             capture_output=True, text=True, encoding="utf-8")
        m = FIRST_BAD.search(out.stdout)
        return m.group(1) if m else None
    finally:
        _git(checkout, "bisect", "reset", check=False)


def run(ws: Workspace, repo_name: str, ref: str | None = None, create: bool = False, do_bisect: bool = True,
        commit: bool = True, now: datetime | None = None) -> Run:
    if repo_name not in ws.repos:
        raise FullError(f"unknown repo {repo_name!r}")
    repo = ws.repos[repo_name]
    cfg = config(repo)
    checkout = Path(cfg["checkout"]).expanduser()
    ensure_checkout(repo, checkout, create)
    sha = target(repo, ref)
    _git(checkout, "checkout", "-q", "--detach", sha)
    now = now or datetime.now(timezone.utc)
    log = ws.root / ".foreman" / "run" / "full" / f"{repo_name}-{sha[:10]}.log"
    green, seconds = _run_command(cfg["command"], checkout, log)
    state = read_state(ws, repo_name)
    result = Run(repo=repo_name, sha=sha, green=green, seconds=seconds, log=log)
    on_default = ref is None
    if on_default:
        state.update(last_run_sha=sha, last_run_at=_iso(now), last_run_result="green" if green else "red",
                     last_run_seconds=int(seconds))
        if green:
            state.update(last_green_sha=sha, last_green_at=_iso(now))
        write_state(ws, repo_name, state)
    if not green and on_default:
        good = state.get("last_green_sha")
        if do_bisect and good and good != sha:
            result.culprit = bisect(repo, checkout, cfg["command"], sha, good)
            _git(checkout, "checkout", "-q", "--detach", sha)
        result.task = _red_task(ws, repo_name, sha, good, result.culprit, log, cfg["command"], now)
    if commit and ops.is_git(ws):
        ops.commit(ws, f"full {repo_name} {sha[:10]}: {'green' if green else 'red'}", allow_errors=True)
    return result


def _red_task(ws: Workspace, repo: str, bad: str, good: str | None, culprit: str | None, log: Path, command: str,
              now: datetime) -> str:
    tid = f"full-red-{repo}-{bad[:7]}"
    path = ws.ledger_path("tasks") / f"{tid}.md"
    if path.is_file():
        return tid
    if culprit:
        why = f"`git bisect` names `{culprit}` as the first bad commit."
    elif good:
        why = "Bisect could not name one commit (flaky, or a mix of causes): look at the range by hand."
    else:
        why = "There is no earlier green run, so no range to bisect."
    stamp = _iso(now)
    task = Task(path=path, meta={"id": tid, "title": f"Full tier red on {repo} at {bad[:10]}", "repo": repo,
                                 "status": "draft", "tier": "full", "writes": [], "created": stamp,
                                 "updated": stamp},
                body=TASK_BODY.format(repo=repo, bad=bad[:10], good=(good or "none")[:10], culprit=why,
                                      log=log.as_posix(), command=command))
    path.parent.mkdir(parents=True, exist_ok=True)
    write(task)
    return tid

