"""The reconciler: bookkeeping between the ledger and the live sessions, so the coordinator spends no context on it.

A script, not a model. Each tick reads the tasks and `claude agents --json --all`, then:
- renews the lease of a worker whose session is alive;
- moves a finished worker's task to review (Report filed, even one that ends in questions) or blocked (no Report);
- leaves a worker paused on its own background work alone while its lease lasts;
- stops a worker that has run longer than its profile's `max_hours`; it still reports;
- marks a worker that waits for input half way as blocked, and back to working once it runs again;
- puts a task whose session is gone and lease expired to blocked; a claim that never launched back to ready;
- raises one draft task when several tasks report the same failure;
- optionally starts ready tasks (`[reconcile] auto_dispatch`) and due full runs (`run_full`);
- regenerates the board and commits the ledger.
It never decides scope, never merges, never removes a worktree or a session.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import dispatch, full, hooks, ledger, ops
from .config import Workspace
from .tasks import Task, load_all, write

DONE = {"done", "completed", "finished"}
WAITING = {"blocked", "waiting", "needs_input", "input"}
ANSWER = {"", "input needed"}  # `waitingFor` when it is a question, not a prompt that stops work half way
FAILED = {"failed", "error", "errored", "crashed", "killed", "stopped"}
WORKER_BLOCK = "worker:"     # prefix of blocked_on values the reconciler sets (and may clear)
ERROR_LINE = re.compile(r"(error|failed|failure|exception|traceback|cannot|could not|not found)", re.I)


@dataclass
class Tick:
    actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    committed: str | None = None

    def say(self, msg: str) -> None:
        self.actions.append(msg)


def _iso(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def list_agents(claude: str = "claude") -> list[dict]:
    exe = shutil.which(claude) or claude
    out = subprocess.run([exe, "agents", "--json", "--all"], capture_output=True, text=True, encoding="utf-8",
                         timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"claude agents --json failed: {out.stderr.strip()[:300]}")
    return json.loads(out.stdout or "[]")


def _agent_for(task: Task, agents: list[dict]) -> dict | None:
    sid, name = task.meta.get("session"), task.meta.get("writer")
    for a in agents:
        if sid and (a.get("id") == sid or str(a.get("sessionId", "")).startswith(sid)):
            return a
    for a in agents:
        if name and a.get("name") == name and a.get("kind") == "background":
            return a
    return None


def _state(agent: dict) -> str:
    return str(agent.get("state") or agent.get("status") or "").lower()


def last_message(agent: dict) -> str | None:
    """The worker's last assistant text, through the Agent SDK's local session reads, if installed."""
    try:
        from claude_agent_sdk import get_session_messages  # type: ignore
    except ImportError:
        return None
    try:
        for m in reversed(list(get_session_messages(agent["sessionId"]))):
            text = getattr(m, "text", None) or (m.get("text") if isinstance(m, dict) else None)
            if text:
                return text.strip()[:300]
    except Exception:
        return None
    return None


def _set(ws: Workspace, tick: Tick, task: Task, status: str | None, why: str, **fields) -> None:
    fields = {k: v for k, v in fields.items() if v is not None}
    ops.set_task(ws, task.id, status, {k: str(v) for k, v in fields.items()})
    tick.say(f"{task.id}: {task.status} -> {status}: {why}" if status and status != task.status
             else f"{task.id}: {why}")


def _stop_at_limit(ws: Workspace, tick: Tick, t: Task, now: datetime) -> None:
    started = ledger._parse_time(t.meta.get("started", "") or "")
    if started is None or t.repo not in ws.repos:  # dispatched before 0.1.17, or not ours to judge
        return
    name = t.meta.get("profile") or ws.repos[t.repo].data.get("profile") or ws.default_profile
    prof = ws.resolved_profile(name)
    limit = prof.get("max_hours", dispatch.DEFAULT_MAX_H)
    if now - started < timedelta(hours=limit) or (dispatch.run_dir(ws, t.id) / "AGENT_STOP").is_file():
        return
    if "kill-switch" not in prof.get("hooks", []):
        tick.notes.append(f"{t.id}: past max_hours ({limit:g}), but profile {name} has no kill-switch hook to stop it")
        return
    dispatch.stop(ws, t.id, f"it has run for {limit:g} hours, the `max_hours` of profile {name}")
    tick.say(f"{t.id}: past max_hours ({limit:g}): told to stop and report")


def _workers(ws: Workspace, tick: Tick, tasks: list[Task], agents: list[dict], now: datetime) -> None:
    lease_h = ws.data.get("dispatch", {}).get("lease_hours", dispatch.DEFAULT_LEASE_H)
    for t in tasks:
        blocked_by_worker = t.status == "blocked" and str(t.meta.get("blocked_on", "")).startswith(WORKER_BLOCK)
        if t.status not in ("claimed", "working") and not blocked_by_worker:
            continue
        agent = _agent_for(t, agents)
        lease = ledger._parse_time(t.meta.get("lease_until", "") or "")
        if agent is None:
            if t.status == "claimed" and not t.meta.get("session") and lease and lease < now:
                for k in ("writer", "lease_until", "branch", "worktree", "started"):
                    t.meta.pop(k, None)
                write(t)
                _set(ws, tick, t, "ready", "claimed but never started, lease expired")
            elif t.status == "working" and lease and lease < now:
                _set(ws, tick, t, "blocked", "session gone, lease expired",
                     blocked_on=f"{WORKER_BLOCK} session {t.meta.get('session', '?')} is gone; re-dispatch or drop")
            continue
        state = _state(agent)
        ref = agent.get("name") or agent.get("id")
        rd = dispatch.run_dir(ws, t.id)
        # A worker whose Report ends in questions reads as waiting: it has finished all the same.
        asks = state in WAITING and str(agent.get("waitingFor") or "").strip().lower() in ANSWER
        if (state in DONE or asks) and hooks.has_report(t, rd):
            if t.status == "blocked":
                ops.set_task(ws, t.id, "working", force=True)
                t = ops.set_task(ws, t.id)[0]
            _set(ws, tick, t, "review", "worker finished with a Report" + (" and waits for an answer" if asks else "")
                 + ": /foreman:land it")
        elif state in DONE:
            waiting = (hooks.read_record(rd) or {}).get("waiting")
            if waiting and lease and lease > now:
                continue  # its turn ended with work still running in the background, which will wake it
            why = f"{WORKER_BLOCK} {ref} ended without a Report: `claude logs {ref}`"
            if t.meta.get("blocked_on") != why:
                _set(ws, tick, t, None if t.status == "blocked" else "blocked", "worker finished without a Report",
                     blocked_on=why)
        elif state in WAITING:
            if t.status != "blocked":
                hint = last_message(agent)
                _set(ws, tick, t, "blocked", "worker is waiting for input",
                     blocked_on=f"{WORKER_BLOCK} {ref} waits for input: `claude attach {ref}`"
                                + (f" (it said: {hint})" if hint else ""))
        elif state in FAILED:
            if t.status != "blocked":
                _set(ws, tick, t, "blocked", f"worker session {state}",
                     blocked_on=f"{WORKER_BLOCK} {ref} {state}: `claude logs {ref}`, then re-dispatch or drop")
        else:  # alive
            if blocked_by_worker:
                answered = "waits for input" in t.meta["blocked_on"]
                _set(ws, tick, t, "working", "worker is running again")
                if answered:  # the hours it spent waiting for a person are not its own
                    t = ops.set_task(ws, t.id, fields={"started": _iso(now)})[0]
            _stop_at_limit(ws, tick, t, now)
            new_lease = _iso(now + timedelta(hours=lease_h))
            if t.meta.get("lease_until") != new_lease and (lease is None or lease - now < timedelta(hours=lease_h / 2)):
                ops.set_task(ws, t.id, fields={"lease_until": new_lease})
                tick.say(f"{t.id}: lease renewed to {new_lease}")


def _signature(line: str) -> str:
    s = line.strip().lower()
    s = re.sub(r"\S*[/\\]\S*", "<path>", s)
    s = re.sub(r"\d+", "n", s)
    return re.sub(r"\s+", " ", s)[:160]


def shared_failures(ws: Workspace, tasks: list[Task], minimum: int = 3) -> list[tuple[str, list[Task], str]]:
    seen: dict[str, dict[str, Task]] = defaultdict(dict)
    example: dict[str, str] = {}
    for t in tasks:
        if t.status not in ("blocked", "review", "working") or t.id.startswith("shared-failure-"):
            continue
        text = "\n".join([t.sections.get("Report", ""), str(t.meta.get("blocked_on", ""))])
        for line in text.splitlines():
            if ERROR_LINE.search(line) and len(line.strip()) > 12:
                sig = _signature(line)
                seen[sig][t.id] = t
                example.setdefault(sig, line.strip())
    return [(sig, list(ts.values()), example[sig]) for sig, ts in sorted(seen.items()) if len(ts) >= minimum]


def _raise_shared(ws: Workspace, tick: Tick, tasks: list[Task], minimum: int, now: datetime) -> None:
    for sig, group, example in shared_failures(ws, tasks, minimum):
        tid = "shared-failure-" + hashlib.sha1(sig.encode()).hexdigest()[:8]
        path = ws.ledger_path("tasks") / f"{tid}.md"
        if path.exists():
            continue
        repos = sorted({t.repo for t in group})
        ids = ", ".join(sorted(t.id for t in group))
        body = (f"\n## Brief\n{len(group)} tasks ({ids}) report the same failure:\n\n> {example}\n\nFind the one "
                "cause they share (environment, a broken default branch, a tool) and fix it once, rather than in "
                "each task. Raised by the reconciler: decide whether to keep it.\n\n## Validation\n- [ ] V1: the "
                "failure no longer occurs in a fresh worktree of each repo\n\n## Report\n(Written by the worker, "
                "nothing else in this file.)\n\n## Landed meanwhile\n(Written by landing.)\n")
        stamp = _iso(now)
        write(Task(path=path, meta={"id": tid, "title": f"Shared failure across {ids}", "repo": repos[0],
                                    "status": "draft", "writes": [], "created": stamp, "updated": stamp},
                   body=body))
        tick.say(f"{tid}: raised (draft) for {ids}")


def tick(ws: Workspace, agents: list[dict] | None = None, now: datetime | None = None, dispatch_ready: bool | None = None,
         run_full: bool | None = None, commit: bool = True, launch=None) -> Tick:
    now = now or datetime.now(timezone.utc)
    cfg = ws.data.get("reconcile", {})
    out = Tick()
    if agents is None:
        agents = list_agents(ws.data.get("dispatch", {}).get("claude", "claude"))
    tasks, problems = load_all(ws.ledger_path("tasks"))
    for p in problems:
        out.notes.append(f"unreadable task: {p}")
    _workers(ws, out, tasks, agents, now)

    tasks, _ = load_all(ws.ledger_path("tasks"))
    _raise_shared(ws, out, tasks, cfg.get("shared_failure_min", 3), now)

    if dispatch_ready if dispatch_ready is not None else cfg.get("auto_dispatch", False):
        tasks, _ = load_all(ws.ledger_path("tasks"))
        for t in sorted((t for t in tasks if t.status == "ready"), key=lambda t: t.id):
            p = dispatch.plan(ws, t.id, now)
            if any(f.level == "error" for f in p.findings):
                continue
            try:
                kwargs = {"launch": launch} if launch else {}
                d = dispatch.dispatch(ws, t.id, commit=False, now=now, **kwargs)
                out.say(f"{t.id}: dispatched to {d.session_name}")
            except dispatch.DispatchError as e:
                out.notes.append(f"{t.id}: dispatch failed: {e}")

    for name in sorted(ws.repos):
        try:
            why = full.due(ws, name, now)
        except full.FullError as e:
            out.notes.append(f"full {name}: {e}")
            continue
        if not why:
            continue
        if run_full if run_full is not None else cfg.get("run_full", False):
            try:
                r = full.run(ws, name, commit=False, now=now)
                out.say(f"full {name} {r.sha[:10]}: {'green' if r.green else 'red'}"
                        + (f", raised {r.task}" if r.task else ""))
            except full.FullError as e:
                out.notes.append(f"full {name}: {e}")
        else:
            out.notes.append(f"full {name} is due ({why}): `foreman full {name}`")

    tasks, _ = ledger.lint(ws, now=now)
    text = ledger.board(ws, tasks)
    if not ledger.board_is_current(ws, text):
        ledger.write_board(ws, text)
    if commit and out.actions and ops.is_git(ws):
        out.committed = ops.commit(ws, "reconcile: " + "; ".join(out.actions)[:200], allow_errors=True)
    return out


def watch(ws_loader, interval: int, stop_file, echo=print, extra=None) -> None:
    """Tick until `stop_file` appears (or Ctrl-C). Reloads the workspace each time: config may change.

    `extra(ws)` returns more lines for each tick (the runner pass, on a machine that hosts runners); lines that only
    repeat the tick before are said once."""
    last: list[str] = []
    while not stop_file.exists():
        ws = ws_loader()
        t = tick(ws)
        more = extra(ws) if extra else []
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        for line in t.actions + t.notes + (more if more != last else []):
            echo(f"{stamp} {line}")
        last = more
        time.sleep(interval)
    stop_file.unlink(missing_ok=True)
