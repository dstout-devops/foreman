import sys
from datetime import datetime, timedelta, timezone

import pytest

from foreman import full
from foreman.tasks import parse
from tests.conftest import git

CHECK = 'import sys; sys.exit(0 if open("state.txt").read().strip() == "ok" else 1)\n'


def commit(repo, text, msg):
    (repo / "state.txt").write_text(text + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", msg)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def fullrepo(workspace, tmp_path):
    repo = workspace.repo_path
    (repo / "check.py").write_text(CHECK, encoding="utf-8")
    commit(repo, "ok", "check")
    checkout = (tmp_path / "app-full").as_posix()
    cmd = f'"{sys.executable}" check.py'.replace("\\", "/")
    workspace.write_repo(extra=f"[full]\ncommand = '{cmd}'\ncheckout = \"{checkout}\"\nevery_merges = 2\n"
                               "max_age_h = 24\n")
    return workspace


def test_green_run_records_state(fullrepo):
    ws = fullrepo.load()
    with pytest.raises(full.FullError, match="--create"):
        full.run(ws, "app", commit=False)
    r = full.run(ws, "app", create=True, commit=False)
    assert r.green and r.task is None and r.log.is_file()
    state = full.read_state(ws, "app")
    assert state["last_run_result"] == "green" and state["last_green_sha"] == r.sha
    assert full.due(ws, "app") is None


def test_red_run_bisects_and_raises_a_task(fullrepo):
    ws = fullrepo.load()
    repo = fullrepo.repo_path
    green = full.run(ws, "app", create=True, commit=False).sha
    commit(repo, "ok", "harmless 1")
    bad = commit(repo, "broken", "breaks it")
    commit(repo, "broken", "harmless 2")
    assert full.due(ws, "app") == "3 merges since the last run"
    r = full.run(ws, "app", commit=False)
    assert not r.green and r.culprit == bad
    task = parse(ws.ledger_path("tasks") / f"{r.task}.md")
    assert task.status == "draft" and task.meta["tier"] == "full"
    assert bad in task.sections["Brief"] and green[:10] in task.sections["Brief"]
    state = full.read_state(ws, "app")
    assert state["last_run_result"] == "red" and state["last_green_sha"] == green


def test_ref_run_does_not_touch_state(fullrepo):
    ws = fullrepo.load()
    git(fullrepo.repo_path, "checkout", "-q", "-b", "feature")
    commit(fullrepo.repo_path, "broken", "feature breaks")
    git(fullrepo.repo_path, "checkout", "-q", "main")
    r = full.run(ws, "app", ref="feature", create=True, commit=False)
    assert not r.green and r.task is None and full.read_state(ws, "app") == {}


def test_due_by_age(fullrepo):
    ws = fullrepo.load()
    assert full.due(ws, "app") == "never run"
    full.run(ws, "app", create=True, commit=False)
    commit(fullrepo.repo_path, "ok", "one more")
    assert full.due(ws, "app") is None
    later = datetime.now(timezone.utc) + timedelta(hours=30)
    assert "h ago" in full.due(ws, "app", now=later)


def test_dirty_checkout_is_refused(fullrepo, tmp_path):
    ws = fullrepo.load()
    full.run(ws, "app", create=True, commit=False)
    (tmp_path / "app-full" / "check.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(full.FullError, match="local changes"):
        full.run(ws, "app", commit=False)


def test_no_checkout_configured(workspace):
    with pytest.raises(full.FullError, match="no \\[full\\] checkout"):
        full.run(workspace.load(), "app", commit=False)
    assert full.due(workspace.load(), "app") is None
