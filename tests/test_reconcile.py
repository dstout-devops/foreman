from datetime import datetime, timezone

from foreman import dispatch, hooks, reconcile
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


def filed(workspace, tid, **record):
    import json
    rd = dispatch.run_dir(workspace.load(), tid)
    rd.mkdir(parents=True, exist_ok=True)
    (rd / hooks.RECORD).write_text(json.dumps({"filed": False, "commit": "", "waiting": [], **record}), encoding="utf-8")


def test_foremans_own_note_is_not_a_report(workspace):
    working(workspace, "a", "s1", report=f"{hooks.NO_REPORT}. Read its session: `claude logs s1`.)")
    tick(workspace, [agent("s1", state="done")])
    assert "ended without a Report" in status(workspace, "a").meta["blocked_on"]
    assert not tick(workspace, [agent("s1", state="done")]).actions  # said once, not on every tick


def test_an_earlier_rounds_report_is_not_this_rounds(workspace):
    working(workspace, "a", "s1", report="Ran `make`: ok.", round=2)
    working(workspace, "b", "s2", report="Ran `make`: ok.", round=2)
    filed(workspace, "b", filed=True)
    tick(workspace, [agent("s1", state="done"), agent("s2", state="done")])
    assert status(workspace, "a").status == "blocked" and status(workspace, "b").status == "review"


def test_a_report_that_ends_in_questions_goes_to_review(workspace):
    report = "Ran `make`: ok. Question for the owner: A or B?"
    working(workspace, "a", "s1", report=report)
    working(workspace, "b", "s2", report=report)
    working(workspace, "c", "s3", report=report, status="blocked", blocked_on="worker: foreman-s3 waits for input")
    t = tick(workspace, [agent("s1", state="blocked"),
                         {**agent("s2", state="blocked"), "waitingFor": "permission prompt"},
                         {**agent("s3", state="blocked"), "waitingFor": "input needed"}])
    assert status(workspace, "a").status == "review" and any("waits for an answer" in x for x in t.actions)
    assert status(workspace, "b").status == "blocked"   # stopped half way through something
    assert status(workspace, "c").status == "review"


def test_a_worker_paused_on_background_work_is_left_until_its_lease_ends(workspace):
    working(workspace, "a", "s1")
    working(workspace, "b", "s2", lease="2026-12-19T10:00:00Z")
    for tid in "ab":
        filed(workspace, tid, waiting=["the full suite"])
    tick(workspace, [agent("s1", state="done"), agent("s2", state="done")])
    assert status(workspace, "a").status == "working" and status(workspace, "b").status == "blocked"


def test_max_hours_stops_a_worker_once(workspace):
    working(workspace, "a", "s1", started="2026-12-19T03:59:00Z")   # 8 h 1 min
    working(workspace, "b", "s2", started="2026-12-19T04:01:00Z")   # 7 h 59 min
    working(workspace, "c", "s3")                                   # dispatched before `started` was recorded
    agents = [agent(s, status="busy") for s in ("s1", "s2", "s3")]
    said = "\n".join(tick(workspace, agents).actions)
    assert "a: past max_hours (8)" in said and "b: past" not in said and "c: past" not in said
    ws = workspace.load()
    assert "max_hours" in (dispatch.run_dir(ws, "a") / "AGENT_STOP").read_text(encoding="utf-8")
    assert not (dispatch.run_dir(ws, "b") / "AGENT_STOP").exists()
    assert status(workspace, "a").status == "working"  # it still has its Report to write
    assert "past max_hours" not in "\n".join(tick(workspace, agents).actions)


def test_max_hours_comes_from_the_profile_and_needs_the_kill_switch(workspace):
    prof = workspace.root / "profiles"
    (prof / "long.toml").write_text('extends = "worker-default"\nmax_hours = 12\n', encoding="utf-8")
    (prof / "bare.toml").write_text('role = "worker"\nmax_hours = 0.5\n', encoding="utf-8")
    working(workspace, "a", "s1", started="2026-12-19T02:00:00Z", profile="long")
    working(workspace, "b", "s2", started="2026-12-19T11:00:00Z", profile="bare")
    t = tick(workspace, [agent("s1", status="busy"), agent("s2", status="busy")])
    assert not any("max_hours" in a for a in t.actions)
    assert any("b: past max_hours (0.5)" in n and "kill-switch" in n for n in t.notes)


def test_hours_spent_waiting_for_a_person_do_not_count(workspace):
    working(workspace, "a", "s1", started="2026-12-18T12:00:00Z", status="blocked",
            blocked_on="worker: foreman-s1 waits for input: `claude attach foreman-s1`")
    t = tick(workspace, [agent("s1", status="busy")])
    a = status(workspace, "a")
    assert a.status == "working" and a.meta["started"] == "2026-12-19T12:00:00Z"
    assert not any("max_hours" in x for x in t.actions)
