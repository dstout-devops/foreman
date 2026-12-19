from datetime import datetime, timezone

from foreman import reconcile
from foreman.tasks import parse

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


def agent(sid, state=None, status=None, name=None):
    return {"id": sid, "sessionId": sid + "-0000", "kind": "background", "name": name or f"foreman-{sid}",
            "state": state, "status": status, "cwd": "x", "pid": 1}


def working(workspace, tid, session, lease="2026-12-19T14:00:00Z", report=None, status="working", **meta):
    p = workspace.task(tid, status=status, writer=f"foreman-{tid}", session=session, branch=f"worktree-{tid}",
                       writes=meta.pop("writes", [f"src/{tid}/**"]), lease_until=lease, **meta)
    if report:
        p.write_text(p.read_text(encoding="utf-8").replace("## Report\n", f"## Report\n{report}\n"), encoding="utf-8")
    return p


def status(workspace, tid):
    return parse(workspace.root / "board" / "tasks" / f"{tid}.md")


def tick(workspace, agents, **kw):
    return reconcile.tick(workspace.load(), agents=agents, now=NOW, commit=False, **kw)


def test_finished_with_and_without_report(workspace):
    working(workspace, "a", "s1", report="Ran `make test`: ok.")
    working(workspace, "b", "s2")
    t = tick(workspace, [agent("s1", state="done"), agent("s2", state="done")])
    assert status(workspace, "a").status == "review"
    b = status(workspace, "b")
    assert b.status == "blocked" and "ended without a Report" in b.meta["blocked_on"]
    assert len(t.actions) == 2


def test_waiting_then_running_again(workspace):
    working(workspace, "a", "s1")
    tick(workspace, [agent("s1", state="blocked")])
    a = status(workspace, "a")
    assert a.status == "blocked" and "claude attach foreman-s1" in a.meta["blocked_on"]
    tick(workspace, [agent("s1", status="busy")])
    assert status(workspace, "a").status == "working"


def test_owner_blocks_are_left_alone(workspace):
    workspace.task("a", status="blocked", blocked_on="owner: decide the name", session="s1", writer="foreman-a")
    tick(workspace, [agent("s1", status="busy")])
    assert status(workspace, "a").status == "blocked"


def test_lease_renewal_only_when_alive_and_near_expiry(workspace):
    working(workspace, "a", "s1", lease="2026-12-19T13:00:00Z")      # 1 h left of 8: renew
    working(workspace, "b", "s2", lease="2026-12-19T19:00:00Z")      # 7 h left: leave
    tick(workspace, [agent("s1", status="busy"), agent("s2", status="busy")])
    assert status(workspace, "a").meta["lease_until"] == "2026-12-19T20:00:00Z"
    assert status(workspace, "b").meta["lease_until"] == "2026-12-19T19:00:00Z"


def test_gone_session_and_stale_claim(workspace):
    working(workspace, "a", "s1", lease="2026-12-19T10:00:00Z")
    working(workspace, "b", "s2", lease="2026-12-19T13:00:00Z")      # gone but lease still valid: wait
    workspace.task("c", status="claimed", writer="foreman-c", writes=["src/c/**"], lease_until="2026-12-19T10:00:00Z")
    tick(workspace, [])
    assert status(workspace, "a").status == "blocked"
    assert status(workspace, "b").status == "working"
    c = status(workspace, "c")
    assert c.status == "ready" and "writer" not in c.meta


def test_failed_session(workspace):
    working(workspace, "a", "s1")
    tick(workspace, [agent("s1", state="failed")])
    assert "failed" in status(workspace, "a").meta["blocked_on"]


def test_shared_failure_raises_one_draft(workspace):
    for i, tid in enumerate(("a", "b", "c")):
        working(workspace, tid, f"s{i}", status="review",
                report=f"Ran `make`: error: cannot find module C:/x/{tid}/dep{i}.py (line {i})")
    t = tick(workspace, [])
    raised = [x for x in t.actions if x.startswith("shared-failure-")]
    assert len(raised) == 1
    tid = raised[0].split(":")[0]
    task = status(workspace, tid)
    assert task.status == "draft" and "a, b, c" in task.sections["Brief"]
    assert not [x for x in tick(workspace, []).actions if x.startswith("shared-failure-")]   # once


def test_auto_dispatch_respects_caps(workspace):
    workspace.write_repo(max_writers=1)
    workspace.task("r1", status="ready", writes=["src/x/**"])
    workspace.task("r2", status="ready", writes=["docs/**"])
    t = tick(workspace, [], dispatch_ready=True, launch=lambda argv, cwd: "abc123")
    assert [x for x in t.actions if "dispatched" in x] == ["r1: dispatched to foreman-r1"]
    assert status(workspace, "r1").status == "working" and status(workspace, "r2").status == "ready"


def test_no_dispatch_by_default(workspace):
    workspace.task("r1", status="ready", writes=["src/x/**"])
    assert not tick(workspace, []).actions


def test_tick_commits(git_ws):
    working(git_ws, "a", "s1", report="Ran `make`: ok.")
    from foreman import ops
    ops.commit(git_ws.load(), "seed")
    t = reconcile.tick(git_ws.load(), agents=[agent("s1", state="done")], now=NOW)
    assert t.committed and ops.dirty(git_ws.load()) == []
