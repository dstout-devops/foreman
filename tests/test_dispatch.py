import json

import pytest

from foreman import dispatch, hooks, ops
from foreman.tasks import parse


def ready(workspace, tid="a", **meta):
    return workspace.task(tid, status="ready", writes=meta.pop("writes", ["src/a/**"]), **meta)


def test_plan_renders_settings_and_command(workspace):
    ready(workspace, tier="fast")
    p = dispatch.plan(workspace.load(), "a")
    assert not p.findings
    assert p.session_name == "foreman-a" and p.branch == "worktree-a"
    assert p.worktree == workspace.repo_path / ".claude" / "worktrees" / "a"
    argv = p.argv
    assert argv[:6] == ["claude", "--bg", "--name", "foreman-a", "--worktree", "a"]
    assert "--add-dir" in argv and str(workspace.root) in argv
    assert "`make test`" in argv[-1] and "src/a/**" in argv[-1]
    hooks = p.settings["hooks"]
    assert hooks["PreToolUse"][0]["matcher"] == "*"
    args = hooks["PreToolUse"][0]["hooks"][0]["args"]
    assert args[:3] == ["-m", "foreman.hooks", "worker-pre-tool"] and args[4] == "a"
    assert "Stop" in hooks and "PostToolUse" in hooks
    assert p.settings["env"]["FOREMAN_TASK"] == "a"
    assert "Bash(git push*)" in p.settings["permissions"]["deny"]


def test_plan_refuses_overlap_caps_and_deps(workspace):
    workspace.task("w", status="working", writer="s", branch="b", writes=["src/**"])
    workspace.task("dep", status="ready", writes=["docs/**"])
    ready(workspace, depends_on=["dep"])
    msgs = "\n".join(str(f) for f in dispatch.plan(workspace.load(), "a").findings)
    assert "may overlap" in msgs and "dependency 'dep' is 'ready'" in msgs


def test_plan_refuses_non_ready(workspace):
    workspace.task("a", status="draft", writes=["src/**"])
    assert "only ready tasks" in str(dispatch.plan(workspace.load(), "a").findings[0])


def test_dispatch_claims_launches_and_records(git_ws):
    ready(git_ws)
    ws = git_ws.load()
    ops.commit(ws, "a ready")
    seen = {}

    def fake(argv, cwd):
        seen["argv"], seen["cwd"] = argv, cwd
        assert parse(ws.ledger_path("tasks") / "a.md").status == "claimed"   # claimed before launch
        return "7c98c93a"

    p = dispatch.dispatch(ws, "a", launch=fake)
    t = parse(ws.ledger_path("tasks") / "a.md")
    assert t.status == "working" and t.meta["session"] == "7c98c93a" and t.meta["writer"] == "foreman-a"
    assert seen["cwd"] == git_ws.repo_path
    settings = json.loads(p.settings_path.read_text(encoding="utf-8"))
    assert settings["env"]["FOREMAN_TASK"] == "a"
    assert ops.dirty(ws) == []                                             # .foreman/run is gitignored


def test_dispatch_failure_puts_task_back(git_ws):
    ready(git_ws)
    ws = git_ws.load()

    def boom(argv, cwd):
        raise dispatch.DispatchError("not trusted")

    with pytest.raises(dispatch.DispatchError):
        dispatch.dispatch(ws, "a", launch=boom)
    t = parse(ws.ledger_path("tasks") / "a.md")
    assert t.status == "ready" and "writer" not in t.meta


def test_dispatch_refuses_with_errors(workspace):
    workspace.task("a", status="ready")   # no writes
    with pytest.raises(dispatch.DispatchError, match="no `writes`"):
        dispatch.dispatch(workspace.load(), "a", launch=lambda a, c: "x", commit=False)


def test_launch_parses_session_id(monkeypatch):
    class Out:
        returncode, stdout, stderr = 0, "backgrounded · 7c98c93a · foreman-a\n", ""
    monkeypatch.setattr(dispatch.subprocess, "run", lambda *a, **k: Out())
    assert dispatch._launch(["claude"], None) == "7c98c93a"
    Out.stdout, Out.stderr = "", "Workspace not trusted."
    with pytest.raises(dispatch.DispatchError, match="not trusted"):
        dispatch._launch(["claude"], None)


def test_steer_and_stop_files(workspace):
    ws = workspace.load()
    p = dispatch.steer(ws, "a", "rebase first")
    dispatch.steer(ws, "a", "and rerun")
    assert p.read_text(encoding="utf-8") == "rebase first\n\nand rerun\n"
    assert dispatch.stop(ws, "a", "owner said stop").read_text(encoding="utf-8") == "owner said stop\n"


def test_dispatch_refuses_an_existing_branch(workspace):
    from tests.conftest import git
    ready(workspace)
    git(workspace.repo_path, "branch", "worktree-a")
    with pytest.raises(dispatch.DispatchError, match="branch worktree-a already exists"):
        dispatch.dispatch(workspace.load(), "a", launch=lambda a, c: "x", commit=False)


def test_settings_pin_the_worktree_base(workspace):
    ready(workspace)
    assert dispatch.plan(workspace.load(), "a").settings["worktree"] == {"baseRef": "fresh"}


def test_a_base_adds_a_worktree_create_hook_and_says_so(workspace):
    from tests.conftest import git
    git(workspace.repo_path, "branch", "feature/x")
    ready(workspace, base="feature/x")
    p = dispatch.plan(workspace.load(), "a")
    assert not p.findings
    hook = p.settings["hooks"]["WorktreeCreate"][0]["hooks"][0]
    assert hook["args"][:3] == ["-m", "foreman.hooks", "worker-worktree-create"] and hook["args"][4] == "a"
    assert "starts from `feature/x`" in p.argv[-1]


def test_no_base_no_worktree_create_hook(workspace):
    ready(workspace)
    assert "WorktreeCreate" not in dispatch.plan(workspace.load(), "a").settings["hooks"]


def test_a_missing_base_refuses(workspace):
    ready(workspace, base="no-such-branch")
    msgs = "\n".join(str(f) for f in dispatch.plan(workspace.load(), "a").findings)
    assert "base 'no-such-branch' is not a commit" in msgs


def _round_one(git_ws, status="blocked", **meta):
    from tests.conftest import git
    repo = git_ws.repo_path
    git(repo, "checkout", "-q", "-b", "worktree-a")
    (repo / "src" / "r1.py").write_text("r = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "round 1")
    git(repo, "checkout", "-q", "main")
    git_ws.task("a", status=status, writes=["src/**"], branch="worktree-a", session="s1", writer="foreman-a",
                worktree=(repo / ".claude" / "worktrees" / "a").as_posix(), blocked_on="worker ended", **meta)
    ws = git_ws.load()
    ops.commit(ws, "round 1")
    return ws


def test_again_starts_the_next_round_from_the_previous_branch(git_ws):
    ws = _round_one(git_ws, base="main")
    seen = {}

    def fake(argv, cwd):
        seen["argv"] = argv
        t = parse(ws.ledger_path("tasks") / "a.md")
        assert t.status == "claimed" and t.meta["worktree"].endswith("/worktrees/a-r2")
        return "9f00aa11"

    ended = [{"id": "s1", "name": "foreman-a", "kind": "background", "state": "completed"}]
    rd = dispatch.run_dir(ws, "a")
    rd.mkdir(parents=True, exist_ok=True)
    (rd / hooks.RECORD).write_text('{"filed": true}', encoding="utf-8")
    p = dispatch.dispatch(ws, "a", launch=fake, again=True, agents=ended)
    assert not (rd / hooks.RECORD).exists()  # it spoke for the round before
    t = parse(ws.ledger_path("tasks") / "a.md")
    assert t.status == "working" and t.meta["session"] == "9f00aa11"
    assert t.meta["branch"] == "worktree-a-r2" and t.meta["round"] == 2
    assert t.meta["started"] == t.meta["updated"]
    assert t.meta["previous_branches"] == ["worktree-a"] and t.meta["base"] == "main"
    assert "blocked_on" not in t.meta
    i = seen["argv"].index("--worktree")
    assert seen["argv"][i + 1] == "a-r2" and "round 2" in seen["argv"][-1]
    assert "WorktreeCreate" in p.settings["hooks"]


def test_again_refuses_while_the_previous_worker_runs(git_ws):
    ws = _round_one(git_ws)
    live = [{"id": "s1", "name": "foreman-a", "kind": "background", "state": "running"}]
    with pytest.raises(dispatch.DispatchError, match="still running"):
        dispatch.dispatch(ws, "a", launch=lambda a, c: "x", again=True, agents=live)
    assert parse(ws.ledger_path("tasks") / "a.md").status == "blocked"


def test_again_needs_a_task_in_flight_with_a_branch(git_ws):
    git_ws.task("r", status="ready", writes=["src/**"])
    git_ws.task("d", status="done", writes=["docs/**"], branch="worktree-d")
    git_ws.task("n", status="blocked", writes=["deps/**"], blocked_on="x")
    ws = git_ws.load()
    msgs = {tid: "\n".join(str(f) for f in dispatch.plan(ws, tid, again=True).findings) for tid in "rdn"}
    assert "--again continues" in msgs["r"] and "--again continues" in msgs["d"]
    assert "does not exist" in msgs["d"] and "no `branch`" in msgs["n"]


def test_again_failure_restores_the_previous_round(git_ws):
    ws = _round_one(git_ws)

    def boom(argv, cwd):
        raise RuntimeError("no claude")

    with pytest.raises(RuntimeError):
        dispatch.dispatch(ws, "a", launch=boom, again=True, agents=[])
    t = parse(ws.ledger_path("tasks") / "a.md")
    assert t.status == "blocked" and t.meta["branch"] == "worktree-a" and t.meta["session"] == "s1"
    assert "round" not in t.meta and t.meta["blocked_on"] == "worker ended"


def test_the_profile_decides_the_model_and_the_task_records_it(workspace, monkeypatch):
    monkeypatch.setattr(dispatch, "claude_version", lambda exe: "2.1.354")
    (workspace.root / "profiles" / "p.toml").write_text(
        'extends = "worker-default"\nmodel = "m-1"\nfallback_model = "m-2,m-3"\neffort = "low"\n', encoding="utf-8")
    ready(workspace, profile="p")
    ready(workspace, "b", profile="p", writes=["docs/**"])
    ws = workspace.load()
    argv = dispatch.plan(ws, "a").argv
    for flag, value in (("--model", "m-1"), ("--fallback-model", "m-2,m-3"), ("--effort", "low")):
        assert argv[argv.index(flag) + 1] == value

    dispatch.dispatch(ws, "a", launch=lambda a, c: "s1", commit=False)
    t = parse(ws.ledger_path("tasks") / "a.md")
    assert (t.meta["model"], t.meta["effort"], t.meta["claude_version"]) == ("m-1", "low", "2.1.354")

    def boom(argv, cwd):
        raise dispatch.DispatchError("no")
    with pytest.raises(dispatch.DispatchError):
        dispatch.dispatch(ws, "b", launch=boom, commit=False)
    b = parse(ws.ledger_path("tasks") / "b.md")
    assert b.status == "ready" and not set(dispatch.CLAIM_KEYS) & set(b.meta)


def test_a_round_does_not_keep_the_last_ones_model(git_ws, monkeypatch):
    monkeypatch.setattr(dispatch, "claude_version", lambda exe: "")
    (git_ws.root / "profiles" / "bare.toml").write_text('role = "worker"\n', encoding="utf-8")
    ws = _round_one(git_ws, base="main", profile="bare", model="old", effort="max", claude_version="1.0.0")
    p = dispatch.dispatch(ws, "a", launch=lambda a, c: "s2", again=True, agents=[])
    assert "--model" not in p.argv and not {"model", "effort", "claude_version"} & set(p.task.meta)


def test_claude_version_never_stops_a_dispatch(tmp_path):
    assert dispatch.claude_version(str(tmp_path / "missing")) == ""
