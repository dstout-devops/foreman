"""Changes to the ledger: status transitions, plans, decisions, and committing the workspace.

Every change goes through here so the rules (allowed transitions, required fields, `updated` stamps, a lint-clean
commit) hold whichever session or script makes it.
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path

from . import ledger
from .config import Workspace
from .tasks import STATUSES, Task, TaskFormatError, parse, parse_text, write

# Allowed moves. Anything else needs --force (and a reason in the task's history).
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("ready", "dropped"),
    "ready": ("claimed", "draft", "blocked", "dropped"),
    "claimed": ("working", "ready", "blocked", "dropped"),
    "working": ("review", "ready", "blocked", "dropped"),
    "review": ("landing", "working", "blocked", "dropped"),
    "landing": ("done", "review", "blocked"),
    "blocked": ("draft", "ready", "claimed", "working", "review", "dropped"),
    "done": (),
    "dropped": ("draft",),
}
# Fields a status needs before a task may enter it.
REQUIRES: dict[str, tuple[str, ...]] = {
    "claimed": ("writer", "writes"),
    "working": ("writer", "writes", "branch"),
    "review": ("branch",),
    "landing": ("branch",),
    "blocked": ("blocked_on",),
}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class OpError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def transition_problem(old: str, new: str) -> str | None:
    if new not in STATUSES:
        return f"unknown status {new!r}"
    if old == new or new in TRANSITIONS.get(old, ()):
        return None
    allowed = ", ".join(TRANSITIONS.get(old, ())) or "nothing (terminal)"
    return f"{old} -> {new} is not allowed (from {old}: {allowed})"


def _coerce(key: str, value: str):
    if key in ("writes", "reads", "depends_on"):
        return [v for v in (x.strip() for x in value.split(",")) if v]
    return value


def set_task(ws: Workspace, task_id: str, status: str | None = None, fields: dict[str, str] | None = None,
             unset: list[str] | None = None, force: bool = False, now: str | None = None) -> tuple[Task, str | None]:
    """Change a task's frontmatter. Returns the task and its previous status."""
    path = ws.ledger_path("tasks") / f"{task_id}.md"
    if not path.is_file():
        raise OpError(f"no task {task_id!r} at {path}")
    task = parse(path)
    old = task.status
    for key in unset or []:
        if key in ("id", "repo", "title", "status"):
            raise OpError(f"cannot unset {key!r}")
        task.meta.pop(key, None)
    for key, value in (fields or {}).items():
        if key in ("id", "status"):
            raise OpError(f"set {key!r} with its own option, not as a field")
        task.meta[key] = _coerce(key, value)
    if status and status != old:
        problem = transition_problem(old, status)
        if problem and not force:
            raise OpError(f"{task_id}: {problem}; pass --force to override")
        missing = [k for k in REQUIRES.get(status, ()) if not task.meta.get(k)]
        if missing and not force:
            raise OpError(f"{task_id}: status {status!r} needs {', '.join(missing)}")
        task.meta["status"] = status
        if status != "blocked":
            task.meta.pop("blocked_on", None)
    task.meta["updated"] = now or now_iso()
    write(task)
    parse_text(path.read_text(encoding="utf-8"), path)
    return task, old


# ---- plans and decisions ----------------------------------------------------------------------------------------

def _template(name: str) -> str:
    return files("foreman").joinpath("templates", name).read_text(encoding="utf-8")


def new_plan(ws: Workspace, slug: str, title: str) -> Path:
    if not SLUG.match(slug):
        raise OpError(f"plan name {slug!r} must match {SLUG.pattern}")
    plans = ws.ledger_path("plans")
    for sub in ("active", "completed"):
        if (plans / sub / f"{slug}.md").exists():
            raise OpError(f"plan {slug!r} already exists in plans/{sub}/")
    path = plans / "active" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_template("plan.md").replace("{{title}}", title), encoding="utf-8", newline="\n")
    return path


def plan_tasks(ws: Workspace, tasks: list[Task], plan_path: Path) -> list[Task]:
    rel = plan_path.relative_to(ws.root).as_posix()
    return [t for t in tasks if t.meta.get("plan") == rel]


def complete_plan(ws: Workspace, slug: str, force: bool = False) -> Path:
    plans = ws.ledger_path("plans")
    src = plans / "active" / f"{slug}.md"
    if not src.is_file():
        raise OpError(f"no active plan {slug!r}")
    tasks, _ = ledger.lint(ws)
    open_ = [t.id for t in plan_tasks(ws, tasks, src) if t.status not in ("done", "dropped")]
    if open_ and not force:
        raise OpError(f"plan {slug!r} still has open tasks: {', '.join(open_)}")
    dst = plans / "completed" / f"{slug}.md"
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.replace(dst)
    old_rel, new_rel = src.relative_to(ws.root).as_posix(), dst.relative_to(ws.root).as_posix()
    for t in tasks:
        if t.meta.get("plan") == old_rel:
            t.meta["plan"] = new_rel
            write(t)
    return dst


def _decision_meta(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    try:
        t = parse_text(text, path)
    except TaskFormatError as e:
        raise OpError(str(e)) from None
    return t.meta, t.body


def new_decision(ws: Workspace, slug: str, title: str, supersedes: list[str] | None = None,
                 repos: list[str] | None = None, date: str | None = None) -> Path:
    if not SLUG.match(slug):
        raise OpError(f"decision name {slug!r} must match {SLUG.pattern}")
    date = date or now_iso()[:10]
    ddir = ws.ledger_path("decisions")
    ddir.mkdir(parents=True, exist_ok=True)
    name = f"{date}-{slug}"
    path = ddir / f"{name}.md"
    if path.exists():
        raise OpError(f"{path} already exists")
    for r in repos or []:
        if r not in ws.repos:
            raise OpError(f"unknown repo {r!r}")
    olds = []
    for old in supersedes or []:
        op = ddir / f"{old}.md"
        if not op.is_file():
            raise OpError(f"no decision {old!r} in {ddir}")
        olds.append(op)
    text = (_template("decision.md").replace("{{date}}", date).replace("{{title}}", title)
            .replace("supersedes = []", "supersedes = [" + ", ".join(f'"{p.stem}"' for p in olds) + "]")
            .replace("repos = []", "repos = [" + ", ".join(f'"{r}"' for r in repos or []) + "]"))
    path.write_text(text, encoding="utf-8", newline="\n")
    for op in olds:
        meta, body = _decision_meta(op)
        meta["status"] = "superseded"
        meta["superseded_by"] = name
        write(Task(path=op, meta=meta, body=body))
    return path


# ---- the workspace's own git ------------------------------------------------------------------------------------

def _git(ws: Workspace, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    out = subprocess.run(["git", "-C", str(ws.root), *args], capture_output=True, text=True, encoding="utf-8")
    if check and out.returncode != 0:
        raise OpError(f"git {' '.join(args)}: {out.stderr.strip() or out.stdout.strip()}")
    return out


def is_git(ws: Workspace) -> bool:
    out = _git(ws, "rev-parse", "--show-toplevel", check=False)
    return out.returncode == 0 and Path(out.stdout.strip()).resolve() == ws.root.resolve()


def dirty(ws: Workspace) -> list[str]:
    """Workspace paths with uncommitted changes (gitignored run files excluded by .gitignore)."""
    if not is_git(ws):
        return []
    out = _git(ws, "status", "--porcelain", "--untracked-files=all")
    return [line[3:].strip().strip('"') for line in out.stdout.splitlines() if line.strip()]


def has_head(ws: Workspace) -> bool:
    return _git(ws, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def bad_transitions(ws: Workspace, tasks: list[Task]) -> list[ledger.Finding]:
    """Status changes since the last commit that TRANSITIONS does not allow (a hand edit that skipped `task set`)."""
    if not is_git(ws) or not has_head(ws):
        return []
    findings = []
    for t in tasks:
        rel = t.path.relative_to(ws.root).as_posix()
        out = _git(ws, "show", f"HEAD:{rel}", check=False)
        if out.returncode != 0:
            continue
        try:
            old = parse_text(out.stdout, t.path).status
        except TaskFormatError:
            continue
        problem = transition_problem(old, t.status) if t.status in STATUSES else None
        if problem:
            findings.append(ledger.Finding("warn", f"tasks/{t.path.name}", f"since the last commit: {problem}"))
    return findings


def commit(ws: Workspace, message: str, push: bool = False, allow_errors: bool = False) -> str | None:
    """Regenerate the board, refuse on lint errors, commit everything in the workspace. Returns the new sha."""
    if not is_git(ws):
        raise OpError(f"{ws.root} is not a git repository (run `git init` there)")
    tasks, findings = ledger.lint(ws)
    ledger.write_board(ws, ledger.board(ws, tasks))
    errors = [f for f in findings if f.level == "error"]
    if errors and not allow_errors:
        raise OpError("lint errors; fix them or pass --allow-errors:\n" + "\n".join(f"  {f}" for f in errors))
    if not dirty(ws):
        return None
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", message)
    sha = _git(ws, "rev-parse", "--short", "HEAD").stdout.strip()
    if push:
        if not _git(ws, "remote", check=False).stdout.strip():
            raise OpError(f"committed {sha}, but the workspace has no remote to push to")
        _git(ws, "push", "-q", "origin", "HEAD")
    return sha
