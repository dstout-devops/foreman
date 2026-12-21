import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from foreman import hooks

RUN_PY = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "run.py"


@pytest.fixture(autouse=True)
def _no_role(monkeypatch):
    monkeypatch.delenv("FOREMAN_ROLE", raising=False)


def call(event, payload, capsys):
    code = hooks.main([event], stdin=io.StringIO(json.dumps(payload)))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_outside_a_workspace_is_silent(tmp_path, capsys):
    for event in hooks.HANDLERS:
        assert call(event, {"cwd": str(tmp_path)}, capsys) == (0, "", "")


def test_worker_gets_no_coordinator_hooks(workspace, capsys, monkeypatch):
    monkeypatch.setenv("FOREMAN_ROLE", "worker")
    assert call("session-start", {"cwd": str(workspace.root)}, capsys) == (0, "", "")


def test_session_start_injects_brief(workspace, capsys):
    workspace.task("a", status="blocked", blocked_on="owner: name it")
    sub = workspace.root / "board"
    code, out, _ = call("session-start", {"cwd": str(sub), "source": "compact"}, capsys)
    ctx = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and ctx["hookEventName"] == "SessionStart"
    assert ctx["additionalContext"].startswith("Context was just compacted")
    assert "Never pass by weakening the oracle" in ctx["additionalContext"]
    assert "blocked on owner: name it" in ctx["additionalContext"]


def test_session_start_caps_context(workspace, capsys):
    (workspace.root / "CONSTRAINTS.md").write_text("x" * 30000, encoding="utf-8")
    ws_toml = workspace.root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace("max_chars = 8000", "max_chars = 50000"),
                       encoding="utf-8")
    _, out, _ = call("session-start", {"cwd": str(workspace.root)}, capsys)
    assert len(json.loads(out)["hookSpecificOutput"]["additionalContext"]) <= hooks.CONTEXT_CAP


def test_session_start_reports_config_errors(workspace, capsys):
    (workspace.root / "repos" / "bad.toml").write_text("path = 3\n", encoding="utf-8")
    _, out, _ = call("session-start", {"cwd": str(workspace.root)}, capsys)
    assert "configuration problems" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_pre_compact_blocks_when_dirty(git_ws, capsys):
    git_ws.task("a")
    for payload in ({"trigger": "manual"}, {}):
        _, out, _ = call("pre-compact", {"cwd": str(git_ws.root), **payload}, capsys)
        decision = json.loads(out)
        assert decision["decision"] == "block" and "board/tasks/a.md" in decision["reason"]


def test_pre_compact_never_blocks_an_automatic_one(git_ws, capsys):
    git_ws.task("a")
    _, out, _ = call("pre-compact", {"cwd": str(git_ws.root), "trigger": "auto"}, capsys)
    assert out.startswith("This is a foreman coordinator session")
    assert "uncommitted changes" in out and "board/tasks/a.md" in out


def test_pre_compact_steers_when_clean(git_ws, capsys):
    _, out, _ = call("pre-compact", {"cwd": str(git_ws.root), "trigger": "manual"}, capsys)
    assert out.startswith("This is a foreman coordinator session")


def test_pre_compact_policy_off(git_ws, capsys):
    ws_toml = git_ws.root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace(
        "block_precompact_when_dirty = true", "block_precompact_when_dirty = false"), encoding="utf-8")
    _, out, _ = call("pre-compact", {"cwd": str(git_ws.root)}, capsys)
    assert out.startswith("This is a foreman")


def test_stop_regenerates_board_and_blocks_on_errors(workspace, capsys):
    board = workspace.root / "board" / "BOARD.md"
    workspace.task("ok")
    assert call("stop", {"cwd": str(workspace.root)}, capsys) == (0, "", "")
    assert "| ok |" in board.read_text(encoding="utf-8")
    workspace.task("bad", repo="ghost")
    _, out, _ = call("stop", {"cwd": str(workspace.root)}, capsys)
    d = json.loads(out)
    assert d["decision"] == "block" and "unknown repo 'ghost'" in d["reason"]
    assert call("stop", {"cwd": str(workspace.root), "stop_hook_active": True}, capsys) == (0, "", "")


def test_handler_crash_does_not_block(workspace, capsys, monkeypatch):
    monkeypatch.setitem(hooks.HANDLERS, "stop", lambda p, r: 1 / 0)
    code, out, err = call("stop", {"cwd": str(workspace.root)}, capsys)
    assert code == 1 and out == "" and "ZeroDivisionError" in err


def test_bad_stdin_is_tolerated(tmp_path, capsys):
    assert hooks.main(["stop"], stdin=io.StringIO("not json")) == 0


def test_plugin_runner_is_fast_and_silent_outside(tmp_path):
    """The real entry point the plugin calls, as a fresh process, outside any workspace."""
    start = time.perf_counter()
    out = subprocess.run([sys.executable, str(RUN_PY), "stop"], input=json.dumps({"cwd": str(tmp_path)}),
                         capture_output=True, text=True, cwd=tmp_path)
    elapsed = time.perf_counter() - start
    assert out.returncode == 0 and out.stdout == "" and out.stderr == ""
    assert elapsed < 2.0, f"took {elapsed:.2f}s"


def test_plugin_runner_in_a_workspace(workspace):
    out = subprocess.run([sys.executable, str(RUN_PY), "session-start"],
                         input=json.dumps({"cwd": str(workspace.root), "source": "startup"}),
                         capture_output=True, text=True, cwd=workspace.root)
    assert out.returncode == 0
    assert "foreman brief" in json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
