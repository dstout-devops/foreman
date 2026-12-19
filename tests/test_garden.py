from datetime import datetime, timezone

from foreman import garden, ops
from tests.conftest import git

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def kinds(items):
    return sorted(i.kind for i in items)


def test_clean_workspace_has_nothing(git_ws):
    assert garden.run(git_ws.load(), now=NOW) == []


def test_stale_lease_and_dropped_dependency(workspace):
    workspace.task("old", status="ready", updated="2026-11-01T00:00:00Z")
    workspace.task("gone", status="dropped", updated="2026-12-18T00:00:00Z")
    workspace.task("w", status="working", writer="s", branch="b", writes=["src/**"],
                   lease_until="2026-12-18T00:00:00Z", updated="2026-12-18T00:00:00Z")
    workspace.task("dep", status="ready", depends_on=["gone"], updated="2026-12-18T00:00:00Z")
    items = garden.run(workspace.load(), now=NOW)
    assert kinds(items) == ["dependency", "lease", "stale"]


def test_orphan_and_missing_worktrees(workspace, tmp_path):
    repo = workspace.repo_path
    wt = tmp_path / "wt-orphan"
    git(repo, "worktree", "add", "-q", "-b", "orphan", str(wt))
    workspace.task("w", status="working", writer="s", branch="b", writes=["src/**"],
                   worktree=(tmp_path / "missing").as_posix(), updated="2026-12-18T00:00:00Z")
    items = [i for i in garden.run(workspace.load(), now=NOW) if i.kind == "worktree"]
    assert len(items) == 2
    assert any("wt-orphan" in i.message and "orphan" in i.message for i in items)
    assert any("is gone" in i.message for i in items)


def test_claimed_worktree_is_not_orphan(workspace, tmp_path):
    wt = tmp_path / "wt-a"
    git(workspace.repo_path, "worktree", "add", "-q", "-b", "a", str(wt))
    workspace.task("a", status="working", writer="s", branch="a", writes=["src/**"], worktree=wt.as_posix(),
                   updated="2026-12-18T00:00:00Z")
    assert not [i for i in garden.run(workspace.load(), now=NOW) if i.kind == "worktree"]


def test_finished_plan_and_uncommitted(git_ws):
    ws = git_ws.load()
    ops.new_plan(ws, "p", "P")
    git_ws.task("a", status="done", plan="plans/active/p.md", updated="2026-12-18T00:00:00Z")
    assert kinds(garden.run(ws, now=NOW)) == ["commit", "plan"]
