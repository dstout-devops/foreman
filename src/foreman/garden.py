"""`foreman garden`: what has gone stale. It reports and changes nothing; the coordinator acts on the report after
the owner says yes (removing worktrees and branches is the owner's call)."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import ledger, ops
from .config import Workspace
from .tasks import IN_FLIGHT, OPEN

STALE_DAYS = 7
HANDOFF_DAYS = 3


@dataclass(frozen=True)
class Item:
    kind: str
    where: str
    message: str
    action: str

    def __str__(self) -> str:
        return f"[{self.kind}] {self.where}: {self.message}\n    -> {self.action}"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "where": self.where, "message": self.message, "action": self.action}


def _age(value: str | None, now: datetime) -> timedelta | None:
    if not value:
        return None
    t = ledger._parse_time(value)
    return None if t is None else now - t


def _worktrees(repo_path: Path) -> list[tuple[Path, str]]:
    out = subprocess.run(["git", "-C", str(repo_path), "worktree", "list", "--porcelain"],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        return []
    found, path, branch = [], None, ""
    for line in out.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            path = Path(line[9:])
        elif line.startswith("branch "):
            branch = line[7:].removeprefix("refs/heads/")
        elif not line.strip() and path is not None:
            found.append((path, branch))
            path, branch = None, ""
    return found[1:]  # the first entry is the main checkout


def _same(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a).lower() == str(b).lower()


def run(ws: Workspace, now: datetime | None = None, stale_days: int = STALE_DAYS) -> list[Item]:
    now = now or datetime.now(timezone.utc)
    tasks, findings = ledger.lint(ws, now=now)
    items: list[Item] = []
    by_id = {t.id: t for t in tasks}

    for f in findings:
        if f.level == "error":
            items.append(Item("lint", f.where, f.message, "fix it: the ledger should always lint clean"))
    for t in tasks:
        where = f"tasks/{t.path.name}"
        age = _age(t.meta.get("updated"), now)
        if t.status in OPEN and age and age > timedelta(days=stale_days):
            items.append(Item("stale", where, f"{t.status} and untouched for {age.days} days",
                              "move it on, block it with a reason, or drop it"))
        lease = _age(t.meta.get("lease_until"), now)
        if t.status in IN_FLIGHT and lease and lease > timedelta(0):
            items.append(Item("lease", where, f"lease expired {lease.days}d {lease.seconds // 3600}h ago",
                              "check the worker (`claude agents`); re-dispatch or set it back to ready"))
        for dep in t.meta.get("depends_on", []):
            if dep in by_id and by_id[dep].status == "dropped" and t.status in OPEN:
                items.append(Item("dependency", where, f"depends on dropped task {dep!r}",
                                  "re-plan it or drop it too"))

    for name, repo in sorted(ws.repos.items()):
        if not repo.path.is_dir():
            continue
        claimed = {Path(t.meta["worktree"]) for t in tasks
                   if t.repo == name and t.status in IN_FLIGHT and t.meta.get("worktree")}
        for path, branch in _worktrees(repo.path):
            if not any(_same(path, c) for c in claimed):
                items.append(Item("worktree", f"repos/{name}", f"{path} ({branch or 'detached'}) belongs to no "
                                  "task in flight", "ask the owner: keep, or remove with its branch if merged"))
        for t in tasks:
            wt = t.meta.get("worktree")
            if t.repo == name and t.status in IN_FLIGHT and wt and not Path(wt).is_dir():
                items.append(Item("worktree", f"tasks/{t.path.name}", f"worktree {wt} is gone",
                                  "re-dispatch or set the task back to ready"))

    active = ws.ledger_path("plans") / "active"
    for plan in sorted(active.glob("*.md")) if active.is_dir() else []:
        ptasks = ops.plan_tasks(ws, tasks, plan)
        if ptasks and all(t.status in ("done", "dropped") for t in ptasks):
            items.append(Item("plan", plan.relative_to(ws.root).as_posix(), "every task is done or dropped",
                              f"write its retrospective, then `foreman plan done {plan.stem}`"))

    handoff = ws.ledger_path("handoff")
    if handoff.is_file():
        mtime = datetime.fromtimestamp(handoff.stat().st_mtime, tz=timezone.utc)
        if now - mtime > timedelta(days=HANDOFF_DAYS) and any(t.status in IN_FLIGHT for t in tasks):
            items.append(Item("handoff", "handoff/LATEST.md", f"{(now - mtime).days} days old while work is in "
                              "flight", "rotate (/foreman:rotate) so the next session starts from today"))

    changed = ops.dirty(ws)
    if changed:
        items.append(Item("commit", "workspace", f"{len(changed)} uncommitted paths",
                          "`foreman commit -m \"...\"` so the state survives this session"))
    return items

