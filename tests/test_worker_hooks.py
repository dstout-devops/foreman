import io
import json
import os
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


def test_hook_input_is_utf8_whatever_the_platform_encoding(workspace, tmp_path):
    """Claude Code sends UTF-8; a Windows Python reads stdin as cp1252 unless told otherwise."""
    setup(workspace, tmp_path)
    spec = hooks.worker_hooks(sys.executable, workspace.root, "a", ALL.split(","))["Stop"][0]["hooks"][0]
    text = "Ran `make test`: 626\u2013853 ms \u2192 ok, \u00e9"
    out = subprocess.run([spec["command"], *spec["args"]], capture_output=True,
                         input=json.dumps({"last_assistant_message": f"REPORT\n{text}"}, ensure_ascii=False).encode("utf-8"),
                         env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252:replace"})
    assert out.returncode == 0, out.stderr
    assert report_of(workspace) == text


def stop(workspace, capsys, message, **payload):
    return call("worker-stop", {"last_assistant_message": message, **payload}, workspace, capsys)[1]


def record(workspace):
    return hooks.read_record(dispatch.run_dir(workspace.load(), "a"))


GOOD = "REPORT\nRan `make test`: 9 passed."


def test_a_filed_report_survives_a_later_answer(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    stop(workspace, capsys, GOOD)
    assert stop(workspace, capsys, "Yes, that is right.") is None
    assert stop(workspace, capsys, "As I said.", stop_hook_active=True) is None
    assert report_of(workspace) == "Ran `make test`: 9 passed." and record(workspace)["filed"]
    # a newer Report replaces it, but not one that names no evidence, until the worker has been asked once
    assert "no evidence" in stop(workspace, capsys, "REPORT\nAll good.")["reason"]
    assert "9 passed" in report_of(workspace)
    stop(workspace, capsys, "REPORT\nRan `make test`: 10 passed.")
    assert "10 passed" in report_of(workspace)


def test_new_commits_after_the_report_want_a_new_one(workspace, tmp_path, capsys):
    from tests.conftest import git
    wt, _ = setup(workspace, tmp_path)
    git(wt, "init", "-q")
    git(wt, "config", "user.email", "test@example.com")
    git(wt, "config", "user.name", "test")
    git(wt, "commit", "-q", "--allow-empty", "-m", "one")
    stop(workspace, capsys, GOOD)
    assert record(workspace)["commit"] == git(wt, "rev-parse", "HEAD").strip()
    assert stop(workspace, capsys, "Sure.") is None
    git(wt, "commit", "-q", "--allow-empty", "-m", "two")
    assert "end with your Report" in stop(workspace, capsys, "Fixed that too.")["reason"]


def test_a_worker_paused_on_background_work_is_let_go(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    running = [{"id": "1", "type": "shell", "status": "running", "description": "the full suite"}]
    for active in (False, True):
        assert stop(workspace, capsys, "Waiting for the suite.", background_tasks=running, stop_hook_active=active) is None
    assert "Written by the worker" in report_of(workspace)
    assert record(workspace) == {"filed": False, "commit": "", "waiting": ["the full suite"]}
    # nothing left running: the Report is due
    ended = [{**running[0], "status": "completed"}]
    assert stop(workspace, capsys, "It passed.", background_tasks=ended)["decision"] == "block"
    assert stop(workspace, capsys, GOOD, background_tasks=running) is None and record(workspace)["filed"]


def test_an_earlier_rounds_report_is_kept_but_does_not_count(workspace, tmp_path, capsys):
    setup(workspace, tmp_path, report="Round 1: ran `make`: ok.")
    stop(workspace, capsys, "bye", stop_hook_active=True)
    assert report_of(workspace) == "Round 1: ran `make`: ok." and record(workspace)["filed"] is False


def test_a_late_steer_is_delivered_when_the_worker_ends(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    dispatch.steer(workspace.load(), "a", "leave the parser alone")
    out = stop(workspace, capsys, GOOD)
    assert out["decision"] == "block" and "leave the parser alone" in out["reason"]
    assert "9 passed" in report_of(workspace)  # filed first, so the steer cannot lose it
    assert stop(workspace, capsys, GOOD, stop_hook_active=True) is None
    # not to a worker that was told to stop
    dispatch.steer(workspace.load(), "a", "more")
    dispatch.stop(workspace.load(), "a", "owner changed plan")
    assert stop(workspace, capsys, GOOD) is None


def test_steer_alone_still_gets_a_stop_hook_that_does_not_nag(workspace, tmp_path, capsys):
    setup(workspace, tmp_path)
    assert "Stop" in hooks.worker_hooks(sys.executable, workspace.root, "a", ["steer"])
    assert "Stop" not in hooks.worker_hooks(sys.executable, workspace.root, "a", ["write-scope"])
    assert call("worker-stop", {"last_assistant_message": "done"}, workspace, capsys, on="steer") == (0, None)
    assert "Written by the worker" in report_of(workspace)


def guard(workspace, stdin, *args):
    spec = hooks.worker_hooks(sys.executable, workspace.root, "a", ALL.split(","),
                              task_path=workspace.root / "board" / "tasks" / "a.md")["PreToolUse"][0]["hooks"][0]
    assert spec["onFailure"] == "block"
    return subprocess.run([spec["command"], *spec["args"]], input=stdin.encode("utf-8"), capture_output=True)


def test_a_guard_that_cannot_check_refuses(workspace, tmp_path):
    wt, task = setup(workspace, tmp_path)
    edit = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(wt / "src" / "a" / "x.py")}})
    shell = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
    out = guard(workspace, edit)
    assert out.returncode == 0 and not out.stdout
    out = guard(workspace, "not json")
    assert out.returncode == 2 and b"refused" in out.stderr
    # a broken configuration does not reach the guard; a broken task file stops edits and nothing else
    (workspace.root / "workspace.toml").write_text("name = ", encoding="utf-8")
    out = guard(workspace, edit)
    assert out.returncode == 0 and not out.stdout
    task.write_text("+++\nid = \n+++\n", encoding="utf-8")
    out = guard(workspace, edit)
    assert out.returncode == 2 and b"could not check this call" in out.stderr
    assert guard(workspace, shell).returncode == 0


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
