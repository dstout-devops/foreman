import io
import json
import subprocess
import sys

from foreman import dispatch, hooks

ALL = "write-scope,steer,kill-switch,report-check"


def setup(workspace, tmp_path, report="(Written by the worker, nothing else in this file.)"):
    wt = tmp_path / "wt"
    (wt / "src" / "a").mkdir(parents=True)
    p = workspace.task("a", status="working", writer="s", branch="b", writes=["src/a/**"], worktree=wt.as_posix())
    p.write_text(p.read_text(encoding="utf-8").replace("## Report\n", f"## Report\n{report}\n"), encoding="utf-8")
    return wt, p


def call(event, payload, workspace, capsys, on=ALL):
    code = hooks.main([event, str(workspace.root), "a", on], stdin=io.StringIO(json.dumps(payload)))
    out = capsys.readouterr().out
    return code, (json.loads(out) if out else None)


def decision(out):
    return out["hookSpecificOutput"]["permissionDecision"] if out else "allow"


def edit(path, **inp):
    return {"tool_name": inp.pop("tool", "Edit"), "tool_input": {"file_path": str(path), **inp}}


def test_write_scope(workspace, tmp_path, capsys):
    wt, _ = setup(workspace, tmp_path)
    assert decision(call("worker-pre-tool", edit(wt / "src" / "a" / "x.py"), workspace, capsys)[1]) == "allow"
    _, out = call("worker-pre-tool", edit(wt / "src" / "b.py"), workspace, capsys)
    assert decision(out) == "deny" and "outside this task's `writes`" in out["hookSpecificOutput"]["permissionDecisionReason"]
    _, out = call("worker-pre-tool", edit(tmp_path / "elsewhere.py"), workspace, capsys)
    assert "outside your worktree" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert call("worker-pre-tool", {"tool_name": "Bash", "tool_input": {"command": "ls"}}, workspace, capsys)[1] is None
    # write-scope off: any path in the worktree is allowed
    assert decision(call("worker-pre-tool", edit(wt / "src" / "b.py"), workspace, capsys, on="steer")[1]) == "allow"


def test_task_file_is_never_edited_by_the_worker(workspace, tmp_path, capsys):
    _, task = setup(workspace, tmp_path)
    for bad in (edit(task, old_string="(Written by the worker", new_string="Branch b"),
                edit(task, tool="Write", content="+++\n+++\n")):
        _, out = call("worker-pre-tool", bad, workspace, capsys)
        assert decision(out) == "deny" and "final message" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_kill_switch(workspace, tmp_path, capsys):
    wt, task = setup(workspace, tmp_path)
    dispatch.stop(workspace.load(), "a", "owner changed plan")
    _, out = call("worker-pre-tool", {"tool_name": "Bash", "tool_input": {"command": "make"}}, workspace, capsys)
    assert decision(out) == "deny" and "owner changed plan" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert decision(call("worker-pre-tool", edit(wt / "src" / "a" / "x.py"), workspace, capsys)[1]) == "deny"


def test_steer_is_delivered_once(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    ws = workspace.load()
    dispatch.steer(ws, "a", "rebase on main")
    _, out = call("worker-post-tool", {"tool_name": "Bash"}, workspace, capsys)
    assert "rebase on main" in out["hookSpecificOutput"]["additionalContext"]
    assert call("worker-post-tool", {"tool_name": "Bash"}, workspace, capsys)[1] is None
    assert (dispatch.run_dir(ws, "a") / "STEER-1.done").is_file()


def report_of(workspace):
    from foreman.tasks import parse
    return parse(workspace.root / "board" / "tasks" / "a.md").sections["Report"]


def test_report_check_blocks_without_report(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    _, out = call("worker-stop", {"last_assistant_message": "All done!"}, workspace, capsys)
    assert out["decision"] == "block" and "a line reading `REPORT`" in out["reason"]


def test_report_check_wants_evidence(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    _, out = call("worker-stop", {"last_assistant_message": "REPORT\nAll done, tests pass."}, workspace, capsys)
    assert "no evidence" in out["reason"]


def test_report_is_filed_from_the_final_message(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    msg = "Here is my summary.\n\n## REPORT\nBranch b, commit 1234.\nRan `make test`: 12 passed."
    assert call("worker-stop", {"last_assistant_message": msg}, workspace, capsys) == (0, None)
    assert report_of(workspace) == "Branch b, commit 1234.\nRan `make test`: 12 passed."
    from foreman.tasks import parse
    t = parse(workspace.root / "board" / "tasks" / "a.md")
    assert t.sections["Brief"] == "do it"


def test_second_stop_files_what_there_is(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    assert call("worker-stop", {"stop_hook_active": True, "last_assistant_message": "bye"}, workspace,
                capsys) == (0, None)
    assert "ended without a Report" in report_of(workspace)


def test_worker_hook_as_a_process(workspace, tmp_path):
    """The exact command a worker's settings run."""
    wt, _ = setup(workspace, tmp_path)
    spec = hooks.worker_hooks(sys.executable, workspace.root, "a", ALL.split(","))["PreToolUse"][0]["hooks"][0]
    out = subprocess.run([spec["command"], *spec["args"]], input=json.dumps(edit(wt / "README.md")),
                         capture_output=True, text=True)
    assert out.returncode == 0 and json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def _create(workspace, payload):
    import io
    import contextlib
    from foreman import hooks
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = hooks.main(["worker-worktree-create", str(workspace.root), "a", ""], stdin=io.StringIO(json.dumps(payload)))
    return code, out.getvalue().strip().splitlines()


def test_worktree_create_branches_from_the_task_base(workspace):
    from tests.conftest import git
    repo = workspace.repo_path
    git(repo, "checkout", "-q", "-b", "feature/x")
    (repo / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    git(repo, "checkout", "-q", "main")
    workspace.task("a", status="claimed", writes=["src/**"], base="feature/x")
    code, lines = _create(workspace, {"name": "a", "cwd": str(repo)})
    assert code == 0
    path = repo / ".claude" / "worktrees" / "a"
    assert lines[-1] == path.as_posix() and (path / "src" / "x.py").is_file()
    assert git(path, "branch", "--show-current").strip() == "worktree-a"
    assert git(path, "rev-parse", "HEAD") == git(repo, "rev-parse", "feature/x")


def test_worktree_create_other_names_branch_from_the_callers_head(workspace):
    from tests.conftest import git
    repo = workspace.repo_path
    git(repo, "branch", "feature/x")
    workspace.task("a", status="claimed", writes=["src/**"], base="feature/x")
    code, lines = _create(workspace, {"name": "agent-1", "cwd": str(repo)})
    assert code == 0 and lines[-1].endswith("/.claude/worktrees/agent-1")
    assert git(repo / ".claude" / "worktrees" / "agent-1", "rev-parse", "HEAD") == git(repo, "rev-parse", "main")


def test_worktree_create_refuses_bad_names_and_bases(workspace):
    workspace.task("a", status="claimed", writes=["src/**"], base="nope")
    assert _create(workspace, {"name": "a", "cwd": str(workspace.repo_path)})[0] == 1
    assert _create(workspace, {"name": "../escape", "cwd": str(workspace.repo_path)})[0] == 1


def test_worktree_create_a_later_round_branches_from_the_previous_round(workspace):
    from tests.conftest import git
    repo = workspace.repo_path
    git(repo, "checkout", "-q", "-b", "worktree-a")
    (repo / "src" / "r1.py").write_text("r = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "round 1")
    git(repo, "checkout", "-q", "main")
    wt = (repo / ".claude" / "worktrees" / "a-r2").as_posix()
    workspace.task("a", status="claimed", writes=["src/**"], base="main", worktree=wt,
                   branch="worktree-a-r2", previous_branches=["worktree-a"])
    code, lines = _create(workspace, {"name": "a-r2", "cwd": str(repo)})
    assert code == 0 and lines[-1] == wt
    assert git(repo / ".claude" / "worktrees" / "a-r2", "branch", "--show-current").strip() == "worktree-a-r2"
    assert git(repo / ".claude" / "worktrees" / "a-r2", "rev-parse", "HEAD") == git(repo, "rev-parse", "worktree-a")
