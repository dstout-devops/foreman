import subprocess

import pytest

from foreman import land
from foreman.tasks import parse
from tests.conftest import git


def branch_with(repo, name, files, base="main"):
    git(repo, "checkout", "-q", "-b", name, base)
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"work on {name}")
    git(repo, "checkout", "-q", "main")


REPORT = "Branch b; ran `make test`: 3 passed."


def working(workspace, tid="a", branch="b", writes=("src/**",), report=REPORT, status="working", **meta):
    p = workspace.task(tid, status=status, writer="s", branch=branch, writes=list(writes), **meta)
    if report:
        p.write_text(p.read_text(encoding="utf-8").replace("## Report\n", f"## Report\n{report}\n"), encoding="utf-8")
    return p


def test_check_ok(workspace):
    branch_with(workspace.repo_path, "b", {"src/new.py": "n\n"})
    working(workspace)
    c = land.check(workspace.load(), "a", fetch=False)
    assert c.ok, [str(f) for f in c.findings]
    assert c.paths == ["src/new.py"] and c.tier.tier == "fast"


def test_check_scope_breach_and_empty_report(workspace):
    branch_with(workspace.repo_path, "b", {"src/new.py": "n\n", "Makefile": "x\n"})
    working(workspace, report="")
    msgs = "\n".join(str(f) for f in land.check(workspace.load(), "a", fetch=False).findings)
    assert "changed Makefile, outside writes" in msgs and "Report section is empty" in msgs


def test_check_conflict(workspace):
    repo = workspace.repo_path
    branch_with(repo, "b", {"src/a.py": "a = 'branch'\n"})
    (repo / "src" / "a.py").write_text("a = 'main'\n", encoding="utf-8")
    git(repo, "commit", "-qam", "main moves")
    working(workspace)
    msgs = "\n".join(str(f) for f in land.check(workspace.load(), "a", fetch=False).findings)
    assert "conflicts with main" in msgs and "src/a.py" in msgs


def test_check_escalation_and_missing_branch(workspace):
    branch_with(workspace.repo_path, "b", {".github/ci.yml": "x\n"})
    working(workspace, writes=[".github/**"])
    c = land.check(workspace.load(), "a", fetch=False)
    assert c.tier.tier == "full" and any("tier full before merge" in f.message for f in c.findings)
    working(workspace, tid="z", branch="nope")
    assert "does not exist" in str(land.check(workspace.load(), "z", fetch=False).findings[-1])


def test_open_pr_refuses_local_repos(workspace):
    working(workspace, status="review")
    with pytest.raises(land.LandError, match="local merge"):
        land.open_pr(workspace.load(), "a")


def test_open_pr_pushes_and_records(workspace, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(workspace.repo_path, "remote", "add", "origin", str(remote))
    git(workspace.repo_path, "push", "-q", "origin", "main")
    branch_with(workspace.repo_path, "b", {"src/new.py": "n\n"})
    working(workspace, status="review")
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "gh":
            return subprocess.CompletedProcess(cmd, 0, "https://example.test/pr/1\n", "")
        return subprocess.run(cmd, **kw)

    url = land.open_pr(workspace.load(), "a", runner=runner)
    assert url == "https://example.test/pr/1"
    t = parse(workspace.root / "board" / "tasks" / "a.md")
    assert t.status == "landing" and t.meta["pr"] == url
    assert git(remote, "rev-parse", "b").strip()
    assert calls[-1][:3] == ["gh", "pr", "create"]


def test_done_tells_siblings(workspace):
    repo = workspace.repo_path
    branch_with(repo, "b", {"src/new.py": "n\n"})
    git(repo, "merge", "-q", "--no-ff", "-m", "merge b", "b")
    working(workspace, status="landing")
    workspace.task("sib", status="working", writer="s2", branch="c", writes=["docs/**"])
    workspace.task("other", status="ready", writes=["docs/x/**"])
    ws = workspace.load()
    told = land.done(ws, "a")
    assert told == ["sib"]
    assert parse(ws.root / "board" / "tasks" / "a.md").status == "done"
    sib = parse(ws.root / "board" / "tasks" / "sib.md")
    assert "`a` landed" in sib.sections["Landed meanwhile"]
    assert "Landed meanwhile in app" in (ws.root / ".foreman" / "run" / "sib" / "STEER.md").read_text(encoding="utf-8")
    working(workspace, tid="a2", branch="b", status="landing")
    land.done(ws, "a2")
    assert parse(ws.root / "board" / "tasks" / "sib.md").sections["Landed meanwhile"].count("landed:") == 2


def test_done_refuses_unmerged(workspace):
    branch_with(workspace.repo_path, "b", {"src/new.py": "n\n"})
    working(workspace, status="landing")
    with pytest.raises(land.LandError, match="not merged"):
        land.done(workspace.load(), "a")


def test_done_says_when_already_done_or_not_yet_opened(workspace):
    working(workspace, status="done")
    for force in (False, True):
        with pytest.raises(land.LandError, match="a is already done"):
            land.done(workspace.load(), "a", force=force)
    working(workspace, tid="r", branch="b", status="review")
    with pytest.raises(land.LandError, match="status is 'review', not 'landing': run `foreman land open r` first"):
        land.done(workspace.load(), "r")


def test_mark_review(workspace):
    working(workspace)
    assert land.mark_review(workspace.load(), "a").status == "review"


def test_check_with_a_base_judges_only_the_tasks_commits(workspace):
    repo = workspace.repo_path
    branch_with(repo, "feature/x", {"docs/big.md": "base work\n", "Makefile": "x\n"})
    branch_with(repo, "b", {"src/new.py": "n\n"}, base="feature/x")
    p = working(workspace)
    p.write_text(p.read_text(encoding="utf-8").replace('status = "working"', 'status = "working"\nbase = "feature/x"'),
                 encoding="utf-8")
    c = land.check(workspace.load(), "a", fetch=False)
    assert c.ok, [str(f) for f in c.findings]
    assert c.paths == ["src/new.py"]
    assert any("carries 1 commit(s) of its base feature/x" in str(f) for f in c.findings)


def test_check_wants_this_rounds_report_at_the_branch_tip(workspace):
    import json
    from foreman import dispatch, hooks
    repo = workspace.repo_path
    branch_with(repo, "b", {"src/new.py": "n\n"})
    working(workspace)
    ws = workspace.load()
    rd = dispatch.run_dir(ws, "a")
    rd.mkdir(parents=True)

    def messages(**record):
        (rd / hooks.RECORD).write_text(json.dumps(record), encoding="utf-8")
        return "\n".join(str(f) for f in land.check(ws, "a", fetch=False).findings)

    assert "earlier round's" in messages(filed=False)
    assert "did not run on what would land" in messages(filed=True, commit=git(repo, "rev-parse", "main").strip())
    assert "Report" not in messages(filed=True, commit=git(repo, "rev-parse", "b").strip())
    working(workspace, tid="n", report=f"{hooks.NO_REPORT}. Read its session: `claude logs s`.)")
    assert "the worker filed none" in "\n".join(str(f) for f in land.check(ws, "n", fetch=False).findings)


def test_nobody_is_told_to_rebase(workspace):
    from foreman import dispatch
    repo = workspace.repo_path
    branch_with(repo, "b", {"src/new.py": "n\n"})
    git(repo, "merge", "-q", "--no-ff", "-m", "merge b", "b")
    working(workspace, status="landing")
    workspace.task("sib", status="working", writer="s2", branch="c", writes=["docs/**"])
    ws = workspace.load()
    land.done(ws, "a")
    assert "Rebase on" not in parse(ws.root / "board" / "tasks" / "sib.md").sections["Landed meanwhile"]
    assert "Do not rebase" in (dispatch.run_dir(ws, "sib") / "STEER.md").read_text(encoding="utf-8")
    assert "Never push, rebase" in dispatch.PROMPT


def test_check_refuses_uncommitted_files(workspace, tmp_path):
    repo = workspace.repo_path
    branch_with(repo, "b", {"src/new.py": "n\n"})
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "b")
    working(workspace, worktree=wt.as_posix())

    def errors():
        return "\n".join(str(f) for f in land.check(workspace.load(), "a", fetch=False).findings if f.level == "error")

    assert errors() == ""
    (wt / "src" / "new.py").write_text("changed\n", encoding="utf-8")
    (wt / "src" / "caf\u00e9.py").write_text("x\n", encoding="utf-8")
    assert "src/new.py, src/caf\u00e9.py: these would not land" in errors()
    # a folder that is no longer a worktree says nothing about the branch, and neither does a missing one
    left = repo / ".claude" / "worktrees" / "a"
    left.mkdir(parents=True)
    (left / "junk").write_text("x", encoding="utf-8")
    for where in (left, tmp_path / "gone"):
        working(workspace, worktree=where.as_posix())
        assert errors() == ""


def test_review_verdicts_are_recorded_beside_the_model(workspace):
    working(workspace, model="m-1", effort="medium", claude_version="2.1.354")
    ws = workspace.load()
    land.record_review(ws, "a", "NEEDS_WORK")
    assert land.record_review(ws, "a", "PASS") == "round 1: PASS; model m-1, effort medium, claude 2.1.354"
    t = parse(ws.root / "board" / "tasks" / "a.md")
    assert [r.split(";")[0] for r in t.meta["reviews"]] == ["round 1: NEEDS_WORK", "round 1: PASS"]
    assert t.sections["Report"].strip()  # the rest of the file is left alone
    with pytest.raises(land.LandError):
        land.record_review(ws, "a", "FINE")
    workspace.task("r", status="ready")
    with pytest.raises(land.LandError):
        land.record_review(ws, "r", "PASS")
