import pytest

from foreman import ledger, ops
from foreman.tasks import parse
from tests.conftest import git


def test_transition_table_is_closed():
    for old, news in ops.TRANSITIONS.items():
        for new in news:
            assert new in ops.TRANSITIONS, (old, new)
    assert ops.transition_problem("ready", "claimed") is None
    assert "not allowed" in ops.transition_problem("draft", "working")
    assert "terminal" in ops.transition_problem("done", "ready")
    assert ops.transition_problem("ready", "ready") is None


def test_set_task_happy_path(workspace):
    workspace.task("a", status="ready", writes=["src/a/**"])
    ws = workspace.load()
    task, old = ops.set_task(ws, "a", "claimed", {"writer": "s1"}, now="2026-12-19T00:00:00Z")
    assert old == "ready" and task.status == "claimed"
    task, _ = ops.set_task(ws, "a", "working", {"branch": "feat/a", "writes": "src/a/**, docs/a.md"})
    again = parse(task.path)
    assert again.status == "working" and again.writes == ["src/a/**", "docs/a.md"]
    assert again.sections["Brief"] == "do it"


def test_set_task_refuses_bad_moves_and_missing_fields(workspace):
    workspace.task("a", status="draft")
    ws = workspace.load()
    with pytest.raises(ops.OpError, match="not allowed"):
        ops.set_task(ws, "a", "working")
    ops.set_task(ws, "a", "ready")
    with pytest.raises(ops.OpError, match="needs writer, writes"):
        ops.set_task(ws, "a", "claimed")
    with pytest.raises(ops.OpError, match="needs blocked_on"):
        ops.set_task(ws, "a", "blocked")
    task, _ = ops.set_task(ws, "a", "blocked", {"blocked_on": "owner"})
    task, _ = ops.set_task(ws, "a", "ready")
    assert "blocked_on" not in task.meta                       # cleared on leaving blocked
    task, _ = ops.set_task(ws, "a", "working", force=True)       # force skips both checks
    assert task.status == "working"


def test_set_task_protects_identity(workspace):
    workspace.task("a")
    ws = workspace.load()
    with pytest.raises(ops.OpError):
        ops.set_task(ws, "a", fields={"id": "b"})
    with pytest.raises(ops.OpError):
        ops.set_task(ws, "a", unset=["repo"])
    with pytest.raises(ops.OpError, match="no task"):
        ops.set_task(ws, "zz", "ready")


def test_plan_lifecycle(workspace):
    ws = workspace.load()
    path = ops.new_plan(ws, "net-rework", "Rework the codec")
    assert path.read_text(encoding="utf-8").startswith("# Rework the codec")
    with pytest.raises(ops.OpError, match="already exists"):
        ops.new_plan(ws, "net-rework", "again")
    workspace.task("a", status="working", writer="s", branch="b", writes=["src/**"],
                   plan="plans/active/net-rework.md")
    with pytest.raises(ops.OpError, match="open tasks: a"):
        ops.complete_plan(ws, "net-rework")
    ops.set_task(ws, "a", "dropped")
    dst = ops.complete_plan(ws, "net-rework")
    assert dst.is_file() and not path.exists()
    assert parse(ws.ledger_path("tasks") / "a.md").meta["plan"] == "plans/completed/net-rework.md"
    _, findings = ledger.lint(ws)
    assert not [f for f in findings if "plan" in f.message]


def test_decision_supersedes(workspace):
    ws = workspace.load()
    old = ops.new_decision(ws, "use-pr", "Land by PR", repos=["app"], date="2026-12-01")
    new = ops.new_decision(ws, "local-merge", "Land locally", supersedes=[old.stem], date="2026-12-19")
    assert 'supersedes = ["2026-12-01-use-pr"]' in new.read_text(encoding="utf-8")
    old_meta = parse(old).meta
    assert old_meta["status"] == "superseded" and old_meta["superseded_by"] == "2026-12-19-local-merge"
    with pytest.raises(ops.OpError, match="unknown repo"):
        ops.new_decision(ws, "x", "x", repos=["ghost"])
    with pytest.raises(ops.OpError, match="no decision"):
        ops.new_decision(ws, "y", "y", supersedes=["nope"])


def test_dirty_and_commit(git_ws):
    ws = git_ws.load()
    assert ops.dirty(ws) == []
    git_ws.task("a")
    assert ops.dirty(ws) == ["board/tasks/a.md"]
    sha = ops.commit(ws, "add a")
    assert sha and ops.dirty(ws) == []
    assert "| a | app |" in git(ws.root, "show", "HEAD:board/BOARD.md")   # the board was regenerated and committed
    assert "board/tasks/a.md" in git(ws.root, "show", "--stat", "--format=", "HEAD")
    assert ops.commit(ws, "nothing") is None


def test_commit_refuses_lint_errors(git_ws):
    git_ws.task("a", repo="ghost")
    ws = git_ws.load()
    with pytest.raises(ops.OpError, match="lint errors"):
        ops.commit(ws, "bad")
    assert ops.commit(ws, "bad", allow_errors=True)


def test_commit_needs_git(workspace):
    with pytest.raises(ops.OpError, match="not a git repository"):
        ops.commit(workspace.load(), "x")


def test_bad_transitions_since_head(git_ws):
    p = git_ws.task("a", status="draft")
    ws = git_ws.load()
    ops.commit(ws, "a")
    p.write_text(p.read_text(encoding="utf-8").replace('status = "draft"', 'status = "done"'), encoding="utf-8")
    tasks, _ = ledger.lint(ws)
    found = ops.bad_transitions(ws, tasks)
    assert len(found) == 1 and "draft -> done is not allowed" in found[0].message
