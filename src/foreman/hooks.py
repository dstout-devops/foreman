"""Claude Code hook handlers, run by the plugin as `python <plugin>/hooks/run.py <event>` with the hook input on stdin.

The plugin is installed at user scope, so these run in every session on the machine. Each handler first decides
whether the session is foreman's (its `cwd`, from the hook input and never CLAUDE_PROJECT_DIR, is inside a
workspace) and otherwise exits 0 with no output. A worker (FOREMAN_ROLE=worker) gets no coordinator hooks.

Contract (code.claude.com/docs/en/hooks): SessionStart injects `hookSpecificOutput.additionalContext` (capped at
10,000 characters); PreCompact blocks with `{"decision": "block", "reason": ...}`, and on exit 0 its plain stdout
steers the summary; Stop blocks with `decision`/`reason` and must let go when `stop_hook_active` is true.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CONTEXT_CAP = 9500  # under Claude Code's 10,000-character cap on additionalContext

SUMMARY_STEER = """\
This is a foreman coordinator session. Its state lives on disk in the workspace at {root}, and the next
session start re-injects it (`foreman brief`). In the summary keep: decisions made in this session that are not yet
written to decisions/ or a task file, with their reasons; what the owner asked for and approved, in their words;
task ids being worked on and what was about to happen next. Drop: tool output, file contents and board listings,
which can be re-read from disk."""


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
        if changed:
            shown = ", ".join(changed[:8]) + (f" and {len(changed) - 8} more" if len(changed) > 8 else "")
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


HANDLERS = {"session-start": session_start, "pre-compact": pre_compact, "stop": stop}


def main(argv: list[str] | None = None, stdin=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in HANDLERS:
        print(f"usage: run.py {{{','.join(HANDLERS)}}}", file=sys.stderr)
        return 1
    raw = (stdin or sys.stdin).read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    root = _workspace_for(payload)
    if root is None:
        return 0
    try:
        return HANDLERS[argv[0]](payload, root)
    except Exception as e:  # a broken hook must never wedge a session: report and let it go on
        print(f"foreman hook {argv[0]} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
