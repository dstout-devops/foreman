"""Claude Code hook handlers, run by the plugin as `python <plugin>/hooks/run.py <event>` with the hook input on stdin.

The plugin is installed at user scope, so these run in every session on the machine. Each handler first decides
whether the session is foreman's (its `cwd`, from the hook input and never CLAUDE_PROJECT_DIR, is inside a
workspace) and otherwise exits 0 with no output. A worker (FOREMAN_ROLE=worker) gets no coordinator hooks.

Contract (code.claude.com/docs/en/hooks): SessionStart injects `hookSpecificOutput.additionalContext` (capped at
10,000 characters); PreCompact blocks with `{"decision": "block", "reason": ...}`, and on exit 0 its plain stdout
steers the summary; Stop blocks with `decision`/`reason` and must let go when `stop_hook_active` is true. Its
`background_tasks` and `session_crons` list what will wake the session again. Input and output are UTF-8.
"""
from __future__ import annotations

import json
import os
import re
import sys
from functools import cached_property
from pathlib import Path

CONTEXT_CAP = 9500  # under Claude Code's 10,000-character cap on additionalContext

SUMMARY_STEER = """\
This is a foreman coordinator session. Its state lives on disk in the workspace at {root}, and the next
session start re-injects it (`foreman brief`). In the summary keep: decisions made in this session that are not yet
written to decisions/ or a task file, with their reasons; what the owner asked for and approved, in their words;
task ids being worked on and what was about to happen next. Keep every file path verbatim. Drop: tool output, file
contents and board listings, which can be re-read from disk."""


def _workspace_for(payload: dict):
    if os.environ.get("FOREMAN_ROLE") == "worker":
        return None
    cwd = payload.get("cwd")
    start = Path(cwd) if cwd else Path.cwd()
    if not start.is_dir():
        return None
    # Only the hook input's cwd decides: FOREMAN_WORKSPACE may be set for a worker or a shell, not this session.
    here = start.resolve()
    for d in (here, *here.parents):
        if (d / "workspace.toml").is_file():
            return d
        if (d / ".git").exists():
            # A repository of its own inside the workspace folder (a managed checkout under .foreman/repos, or a
            # worktree of one): a session there works on that repo, it does not coordinate.
            return None
    return None


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj))


def session_start(payload: dict, root: Path) -> int:
    from . import brief, ledger
    from .config import ConfigError, load
    source = payload.get("source", "startup")
    try:
        ws = load(root)
        tasks, findings = ledger.lint(ws)
        text = brief.build(ws, tasks, findings)
    except ConfigError as e:
        text = (f"# foreman: workspace at {root} has configuration problems\n"
                + "\n".join(f"- {p}" for p in e.problems)
                + "\nFix them before coordinating (`foreman lint`).\n")
    head = {"compact": "Context was just compacted. Re-read this; it is the current state from disk.",
            "resume": "Resumed session: the state below is re-read from disk and wins over anything earlier.",
            "clear": "Fresh context after /clear: this is the state from disk.",
            }.get(source, "Coordinator session: this is the state from disk.")
    ctx = f"{head}\n\n{text}"
    if len(ctx) > CONTEXT_CAP:
        ctx = ctx[: CONTEXT_CAP - 60].rstrip() + "\n…(cut: run `foreman brief` for the rest)\n"
    _emit({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}})
    return 0


def pre_compact(payload: dict, root: Path) -> int:
    from . import ops
    from .config import ConfigError, load
    try:
        ws = load(root)
    except ConfigError:
        sys.stdout.write(SUMMARY_STEER.format(root=root))
        return 0
    if ws.data.get("rotation", {}).get("block_precompact_when_dirty", True):
        changed = ops.dirty(ws)
        shown = ", ".join(changed[:8]) + (f" and {len(changed) - 8} more" if len(changed) > 8 else "")
        if changed and payload.get("trigger") == "auto":
            # Nobody sees the reason for a refused automatic compaction, and one refused at the context limit fails
            # the request. The files are on disk: let it through, and have the summary say what to commit.
            sys.stdout.write(SUMMARY_STEER.format(root=root) + "\nAlso keep: the workspace has uncommitted changes "
                             f"({shown}), to be checked and committed with `foreman commit` before anything else.")
            return 0
        if changed:
            _emit({"decision": "block", "reason": (
                f"foreman: the workspace has uncommitted changes ({shown}). Compaction would lose whatever they "
                "do not yet record. Write down any open decisions, then run `foreman commit -m \"...\"` (or "
                "/foreman:rotate to hand off and start fresh), and compact again.")})
            return 0
    sys.stdout.write(SUMMARY_STEER.format(root=root))
    return 0


def stop(payload: dict, root: Path) -> int:
    if payload.get("stop_hook_active"):
        return 0
    from . import ledger, ops
    from .config import ConfigError, load
    try:
        ws = load(root)
    except ConfigError as e:
        _emit({"decision": "block", "reason": "foreman: the workspace config no longer loads:\n"
               + "\n".join(f"  {p}" for p in e.problems[:20]) + "\nFix it before ending the turn."})
        return 0
    tasks, findings = ledger.lint(ws)
    text = ledger.board(ws, tasks)
    if not ledger.board_is_current(ws, text):
        ledger.write_board(ws, text)  # generated and deterministic: keeping it current needs no judgement
    findings += ops.bad_transitions(ws, tasks)
    errors = [f for f in findings if f.level == "error"]
    if errors:
        _emit({"decision": "block", "reason": "foreman lint found errors in the ledger:\n"
               + "\n".join(f"  {f}" for f in errors[:20]) + "\nFix them (or say why they must stay) before ending."})
    return 0


# ---- worker hooks ------------------------------------------------------------------------------------------------
# Not in the plugin's hooks.json: `foreman dispatch` writes them into each worker's settings file, so they exist only
# in worker sessions (a PreToolUse hook in the plugin would start Python on every tool call of every session). The
# workspace and task come as arguments, so nothing depends on how settings env reaches hook processes.

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


class WorkerCtx:
    """What a worker hook works from. The configuration and the task are read only when used: a guard that fails
    refuses the call, so a bad workspace.toml must not be able to stop every worker."""

    def __init__(self, workspace: str, task_id: str, hooks_on: str, task_path: str | None = None):
        self.root = Path(workspace)
        self.task_id = task_id
        self.run_dir = self.root / ".foreman" / "run" / task_id
        self.on = set(filter(None, hooks_on.split(",")))
        self._task_path = task_path

    @cached_property
    def ws(self):
        from .config import load
        return load(self.root)

    @cached_property
    def task_path(self) -> Path:
        # Settings written before 0.1.17 do not pass the path.
        return Path(self._task_path) if self._task_path else self.ws.ledger_path("tasks") / f"{self.task_id}.md"

    @cached_property
    def task(self):
        from .tasks import parse
        return parse(self.task_path)

    def worktree(self, payload: dict) -> Path:
        wt = self.task.meta.get("worktree")
        return Path(wt) if wt else Path(payload.get("cwd") or ".")


def _deny(reason: str) -> int:
    _emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}})
    return 0


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a).replace("\\", "/").lower() == str(b).replace("\\", "/").lower()


def worker_pre_tool(payload: dict, ctx: WorkerCtx) -> int:
    from . import globs
    tool = payload.get("tool_name", "")
    inp = payload.get("tool_input") or {}
    target = inp.get("file_path") or inp.get("notebook_path")

    if "kill-switch" in ctx.on and (ctx.run_dir / "AGENT_STOP").is_file():
        why = (ctx.run_dir / "AGENT_STOP").read_text(encoding="utf-8").strip()
        return _deny(f"The coordinator has stopped this task ({why}). No more tools: end now with your Report as "
                     "your final message (a line `REPORT`, then where you got to).")
    if tool not in EDIT_TOOLS or not target:
        return 0
    if _same_file(Path(target), ctx.task_path):
        return _deny("Your task file belongs to the coordinator. Your Report goes in your final message, after a "
                     "line `REPORT`; the foreman Stop hook writes it into the task file.")
    if "write-scope" not in ctx.on:
        return 0
    root = ctx.worktree(payload)
    try:
        rel = Path(target).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return _deny(f"{target} is outside your worktree {root}; a worker writes only there")
    if globs.match_any(ctx.task.writes, rel):
        return 0
    return _deny(f"{rel} is outside this task's `writes` ({', '.join(ctx.task.writes)}). If the task needs it, say "
                 "so in your Report and stop, or ask the coordinator; do not work around this.")


def _take_steer(ctx: WorkerCtx) -> str | None:
    """The pending steer, marked delivered; None if there is none."""
    steer = ctx.run_dir / "STEER.md"
    if "steer" not in ctx.on or not steer.is_file():
        return None
    text = steer.read_text(encoding="utf-8").strip()
    n = len(list(ctx.run_dir.glob("STEER-*.done"))) + 1
    steer.replace(ctx.run_dir / f"STEER-{n}.done")
    return f"Steer from the foreman coordinator (follow it):\n{text}"


def worker_post_tool(payload: dict, ctx: WorkerCtx) -> int:
    text = _take_steer(ctx)
    if text:
        _emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}})
    return 0


PLACEHOLDER = "(Written by the worker"
NO_REPORT = "(The worker ended without a Report"
RECORD = "report.json"  # in the task's run directory: what this round's last stop filed
REPORT_MARK = re.compile(r"^\s*(?:#+\s*)?REPORT\b:?\s*$", re.M | re.I)


def extract_report(message: str) -> str | None:
    """The Report from a worker's final message: everything after its last line reading `REPORT`."""
    marks = list(REPORT_MARK.finditer(message or ""))
    if not marks:
        return None
    text = message[marks[-1].end():].strip()
    return text or None


def read_record(run_dir: Path) -> dict | None:
    """What this round's worker has filed: {"filed": bool, "commit": str, "waiting": [str]}. None if it has not
    stopped yet (dispatch removes the round before's)."""
    try:
        data = json.loads((run_dir / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_record(ctx: WorkerCtx, filed: bool, commit: str = "", waiting: list[str] | None = None) -> None:
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    (ctx.run_dir / RECORD).write_text(json.dumps({"filed": filed, "commit": commit, "waiting": waiting or []}) + "\n",
                                      encoding="utf-8", newline="\n")


def is_report(text: str) -> bool:
    """Whether a Report section holds a worker's own words: not empty, the template's line or foreman's note."""
    text = text.strip()
    return bool(text) and not text.startswith((PLACEHOLDER, NO_REPORT))


def has_report(task, run_dir: Path) -> bool | None:
    """Whether the task's current round filed its Report. None if that cannot be told: a later round with no
    record, whose section may still hold the round before's."""
    if not is_report(task.sections.get("Report", "")):
        return False
    record = read_record(run_dir)
    if record is not None:
        return bool(record.get("filed"))
    return True if int(task.meta.get("round") or 1) == 1 else None


def _save_report(ctx: WorkerCtx, text: str) -> None:
    from .tasks import parse, set_section, write
    task = parse(ctx.task_path)
    set_section(task, "Report", text)
    write(task)


def _head(ctx: WorkerCtx, payload: dict) -> str:
    """The worktree's commit, or "" if git cannot say."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(ctx.worktree(payload)), "rev-parse", "HEAD"], capture_output=True,
                             text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


ENDED = {"completed", "done", "failed", "killed", "stopped", "cancelled"}


def _waiting_for(payload: dict) -> list[str]:
    """What will wake this session again: its running background tasks and its scheduled wakeups."""
    tasks = [t for t in payload.get("background_tasks") or [] if isinstance(t, dict)
             and str(t.get("status") or "running").lower() not in ENDED]
    crons = [c for c in payload.get("session_crons") or [] if isinstance(c, dict)]
    return ([str(t.get("description") or t.get("command") or t.get("type") or "background task")[:120] for t in tasks]
            + [f"wakeup {c.get('schedule') or c.get('id') or ''}".strip() for c in crons])


def worker_stop(payload: dict, ctx: WorkerCtx) -> int:
    """Isolated worktree sessions cannot edit files outside their worktree, so the worker's Report arrives as its
    final message and this hook (a separate process, outside that isolation) writes it into the task file."""
    report = extract_report(payload.get("last_assistant_message") or "")
    nag = "report-check" in ctx.on and not payload.get("stop_hook_active")
    record = read_record(ctx.run_dir) or {}
    head = _head(ctx, payload)
    filed_now = bool(report) and ("`" in report or not nag)
    if filed_now:
        _save_report(ctx, report)
        _write_record(ctx, True, head)
    if not (ctx.run_dir / "AGENT_STOP").is_file():
        steer = _take_steer(ctx)  # sent after the last tool call: this is the last chance to deliver it
        if steer:
            return _block(f"{steer}\n\nThen end with `REPORT` and your full Report again, brought up to date.")
    if filed_now or "report-check" not in ctx.on:
        return 0
    if not report:
        if record.get("filed") and (not nag or head == record.get("commit")):
            return 0  # reported already; this turn only answered something
        waiting = _waiting_for(payload)
        if waiting:
            if not record.get("filed"):
                _write_record(ctx, False, head, waiting)
            return 0  # paused, not ended: the session wakes when its background work does
    if nag:
        if not report:
            return _block("Before stopping, end with your Report as your final message: a line reading `REPORT`, then "
                          "branch and commits; the exact check commands you ran (in backticks) and their results; "
                          "decisions; discoveries for sibling tasks; questions for the owner. The foreman hook files "
                          "it.")
        return _block("Your Report gives no evidence: name the exact check commands you ran, in backticks, and their "
                      "results (or say why none ran). Then end again with `REPORT` and the full Report.")
    _write_record(ctx, False, head)
    if not is_report(ctx.task.sections.get("Report", "")):  # else it is an earlier round's: keep it
        _save_report(ctx, f"{NO_REPORT}. Read its session: `claude logs "
                     f"{ctx.task.meta.get('session') or ctx.task.meta.get('writer', '?')}`.)")
    return 0


def worker_worktree_create(payload: dict, ctx: WorkerCtx) -> int:
    """WorktreeCreate, only in the settings of a task with a `base`: Claude Code's own `worktree.baseRef` takes only
    "fresh" or "head", so this hook makes the worktree itself. The task's worktree branches from the task's `base`;
    any other (a subagent's) from the HEAD of the session it was asked from. It prints the path, as the hook must."""
    import subprocess
    repo = ctx.ws.repos[ctx.task.repo]
    name = payload.get("name") or ctx.task.id
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or ".." in name:
        print(f"foreman: refusing worktree name {name!r}", file=sys.stderr)
        return 1
    path = repo.path / ".claude" / "worktrees" / name
    own = Path(ctx.task.meta["worktree"]).name if ctx.task.meta.get("worktree") else ctx.task.id
    if name in (ctx.task.id, own):
        # A later round (`dispatch --again`) is cut from the previous round's branch, else from the task's base.
        prev = (ctx.task.meta.get("previous_branches") or [None])[-1] if name != ctx.task.id else None
        base = prev or ctx.task.meta.get("base") or "HEAD"
        where = repo.path
    else:
        base, where = "HEAD", Path(payload.get("cwd") or repo.path)
    sha = subprocess.run(["git", "-C", str(where), "rev-parse", "--verify", "-q", f"{base}^{{commit}}"],
                         capture_output=True, text=True, encoding="utf-8")
    if sha.returncode != 0:
        print(f"foreman: base {base!r} is not a commit in {where}", file=sys.stderr)
        return 1
    out = subprocess.run(["git", "-C", str(repo.path), "worktree", "add", "-b", f"worktree-{name}", str(path),
                          sha.stdout.strip()], capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        print(f"foreman: git worktree add failed: {(out.stderr or out.stdout).strip()[:400]}", file=sys.stderr)
        return 1
    print(path.as_posix())
    return 0


def _block(reason: str) -> int:
    _emit({"decision": "block", "reason": reason})
    return 0


WORKER_HANDLERS = {"worker-pre-tool": worker_pre_tool, "worker-post-tool": worker_post_tool,
                   "worker-stop": worker_stop, "worker-worktree-create": worker_worktree_create}


def worker_hooks(python: str, workspace: Path, task_id: str, hooks_on: list[str], base: str | None = None,
                 task_path: Path | None = None) -> dict:
    """The `hooks` block of a worker's settings file. With a `base`, a WorktreeCreate hook branches from it."""
    tail = [str(task_path)] if task_path else []

    def cmd(event: str) -> dict:
        return {"type": "command", "command": python, "timeout": 20,
                "args": ["-m", "foreman.hooks", event, str(workspace), task_id, ",".join(hooks_on), *tail]}
    out: dict = {"PreToolUse": [{"matcher": "*", "hooks": [{**cmd("worker-pre-tool"), "onFailure": "block"}]}]}
    if "steer" in hooks_on:
        out["PostToolUse"] = [{"matcher": "*", "hooks": [cmd("worker-post-tool")]}]
    if {"report-check", "steer"} & set(hooks_on):
        out["Stop"] = [{"hooks": [cmd("worker-stop")]}]
    if base:
        out["WorktreeCreate"] = [{"hooks": [{**cmd("worker-worktree-create"), "timeout": 120}]}]
    if not ({"kill-switch", "write-scope"} & set(hooks_on)):
        # The task-file guard still needs PreToolUse, but only on edits.
        out["PreToolUse"][0]["matcher"] = "|".join(EDIT_TOOLS)
    return out


HANDLERS = {"session-start": session_start, "pre-compact": pre_compact, "stop": stop}


def _read_input(stdin=None) -> str:
    """The hook input. Claude Code sends UTF-8 whatever the platform's own encoding is (cp1252 on most Windows
    machines), and reads the answer as UTF-8 too."""
    if stdin is not None:
        return stdin.read()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    return sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")


GUARDS = {"worker-pre-tool"}


def _guard_failed(e: Exception) -> int:
    """Refuse the call (exit 2): a check that cannot be made is a denial. `onFailure` in the settings covers the
    failures that never get here, such as a Python that does not start."""
    print(f"foreman could not check this call ({type(e).__name__}: {e}), so it is refused. Try once more; if it is "
          "refused again, end with `REPORT`, where you got to and this message.", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None, stdin=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    events = {**HANDLERS, **WORKER_HANDLERS}
    if not argv or argv[0] not in events:
        print(f"usage: hooks {{{','.join(events)}}} [workspace task hooks]", file=sys.stderr)
        return 1
    raw = _read_input(stdin)
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as e:
        if argv[0] in GUARDS:
            return _guard_failed(e)
        payload = {}
    event = argv[0]
    try:
        if event in WORKER_HANDLERS:
            if len(argv) < 3:
                print("worker hooks take: <workspace> <task> [hooks] [task file]", file=sys.stderr)
                return 1
            ctx = WorkerCtx(argv[1], argv[2], argv[3] if len(argv) > 3 else "", argv[4] if len(argv) > 4 else None)
            return WORKER_HANDLERS[event](payload, ctx)
        root = _workspace_for(payload)
        if root is None:
            return 0
        return HANDLERS[event](payload, root)
    except Exception as e:
        if event in GUARDS:
            return _guard_failed(e)
        # any other broken hook must never wedge a session: report and let it go on
        print(f"foreman hook {event} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
