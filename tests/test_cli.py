"""End to end through the CLI, including the proof that the engine is project-agnostic: a second, unrelated
workspace works with no engine change."""
import json

from foreman import brief, ledger
from foreman.cli import main
from foreman.doctor import spec_allows


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_init_then_lint_board_brief(tmp_path, capsys):
    root = tmp_path / "ws"
    code, out, _ = run(capsys, "init", str(root), "--name", "alpha", "--no-git")
    assert code == 0 and "workspace 'alpha' created" in out
    for rel in ("workspace.toml", "CONSTRAINTS.md", "CLAUDE.md", ".gitignore", "board/BOARD.md",
                "board/tasks/.gitkeep", ".gitattributes", "profiles/worker-default.toml", "handoff/LATEST.md"):
        assert (root / rel).is_file(), rel
    assert "{{" not in (root / "workspace.toml").read_text(encoding="utf-8")
    assert run(capsys, "-w", str(root), "lint")[0] == 0
    assert run(capsys, "-w", str(root), "board", "--check")[0] == 0
    code, out, _ = run(capsys, "-w", str(root), "brief")
    assert code == 0 and "Never pass by weakening the oracle" in out


def test_init_refuses_existing(tmp_path, capsys):
    run(capsys, "init", str(tmp_path / "ws"), "--no-git")
    code, _, err = run(capsys, "init", str(tmp_path / "ws"), "--no-git")
    assert code == 2 and "already a workspace" in err


def test_no_workspace_is_a_usage_error(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FOREMAN_WORKSPACE", raising=False)
    code, _, err = run(capsys, "lint")
    assert code == 2 and "no workspace" in err


def test_env_var_finds_workspace(workspace, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FOREMAN_WORKSPACE", str(workspace.root))
    assert run(capsys, "lint")[0] in (0, 1)


def test_task_new_and_tier_and_explain(workspace, capsys):
    w = str(workspace.root)
    code, out, _ = run(capsys, "-w", w, "task", "new", "fix-net", "--repo", "app", "--title", "Fix the codec",
                       "--writes", "src/net/**")
    assert code == 0
    code, out, _ = run(capsys, "-w", w, "lint")
    assert "1 tasks" in out
    code, out, _ = run(capsys, "-w", w, "tier", "app", "--paths", "src/net/x.py", "docs/a.md")
    assert code == 0 and out.startswith("app: seam  ->  make test-seam")
    code, out, _ = run(capsys, "-w", w, "tier", "app", "--paths", "src/a.py", "--json")
    assert json.loads(out)["tier"] == "fast"
    code, out, _ = run(capsys, "-w", w, "explain", "fix-net")
    assert code == 0 and "engine baseline" in out and "FOREMAN_TASK=fix-net" in out
    code, out, _ = run(capsys, "-w", w, "explain", "--repo", "app", "--json")
    assert json.loads(out)["env"]["FOREMAN_REPO"] == "app"


def test_lint_exit_code_on_errors(workspace, capsys):
    workspace.task("x", repo="ghost")
    code, out, _ = run(capsys, "-w", str(workspace.root), "lint")
    assert code == 1 and "unknown repo 'ghost'" in out


def test_config_errors_exit_2(workspace, capsys):
    (workspace.root / "workspace.toml").write_text('name = "BAD NAME"\nengine = ">=0.1"\n', encoding="utf-8")
    code, _, err = run(capsys, "-w", str(workspace.root), "lint")
    assert code == 2 and "configuration problems" in err


def test_second_unrelated_workspace(tmp_path, make_repo, capsys):
    """Project-agnostic: a workspace for a different kind of project, its own resources and profiles."""
    root = tmp_path / "other"
    run(capsys, "init", str(root), "--name", "other", "--no-git")
    lib = make_repo("lib", {"pkg/core.rs": "fn main(){}\n", "book/intro.md": "i\n"})
    (root / "repos" / "lib.toml").write_text(
        f'path = "{lib.as_posix()}"\nmax_writers = 1\nprofile = "careful"\n'
        'uses_resources = [{ resource = "gpu", globs = ["pkg/**"] }]\n'
        '[tiers]\nrules = [{ glob = "book/**", tier = "lint" }, { glob = "pkg/**", tier = "seam" }]\n'
        '[tiers.commands]\nseam = "cargo test"\n', encoding="utf-8")
    (root / "profiles" / "careful.toml").write_text('extends = "worker-default"\neffort = "max"\n'
                                                    '[permissions]\ndeny_commands = ["cargo publish*"]\n',
                                                    encoding="utf-8")
    ws_toml = root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace("[resources]", "[resources]\ngpu = { capacity = 1 }"),
                       encoding="utf-8")
    w = str(root)
    assert run(capsys, "-w", w, "board")[0] == 0
    code, out, _ = run(capsys, "-w", w, "lint")
    assert code == 0, out
    code, out, _ = run(capsys, "-w", w, "tier", "lib", "--paths", "pkg/core.rs")
    assert out.startswith("lib: seam  ->  cargo test")
    code, out, _ = run(capsys, "-w", w, "explain", "--repo", "lib", "--json")
    assert "Bash(cargo publish*)" in json.loads(out)["permissions"]["deny"]


def test_brief_truncates(workspace):
    ws = workspace.load()
    ws.data["brief"] = {"max_chars": 600}
    text = brief.build(ws, *ledger.lint(ws))
    assert len(text) <= 600 and "truncated" in text


def test_spec_allows():
    assert spec_allows(">=0.1,<0.2", "0.1.0")
    assert spec_allows(">=0.1,<0.2", "0.1.9")
    assert not spec_allows(">=0.1,<0.2", "0.2.0")
    assert spec_allows("==1.2", "1.2.0")
    assert not spec_allows("~1.2", "1.2.0")


def test_doctor_reports_trust_without_changing_it(workspace, tmp_path):
    from foreman import doctor
    cj = tmp_path / "claude.json"
    root = str(workspace.root).replace("\\", "/")
    cj.write_text(json.dumps({"projects": {root.upper(): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
    before = cj.read_text(encoding="utf-8")
    checks = {c.name: c for c in doctor.run(workspace.load(), claude_json=cj)}
    assert checks["trust workspace"].status == "ok"
    assert checks["trust app"].status == "warn" and "not trusted" in checks["trust app"].detail
    assert cj.read_text(encoding="utf-8") == before


def test_repeated_list_options_accumulate(workspace, capsys):
    w = str(workspace.root)
    code, _, _ = run(capsys, "-w", w, "task", "new", "t", "--repo", "app", "--title", "T",
                     "--writes", "src/a/**", "--writes", "docs/**")
    assert code == 0
    code, _, _ = run(capsys, "-w", w, "task", "set", "t", "--set", "tier=fast", "--set", "base=main",
                     "--set", "plan=plans/x.md")
    assert code == 0
    from foreman.tasks import parse
    t = parse(workspace.root / "board" / "tasks" / "t.md")
    assert t.writes == ["src/a/**", "docs/**"]
    assert (t.meta["tier"], t.meta["base"], t.meta["plan"]) == ("fast", "main", "plans/x.md")


def test_tier_reads_the_worktree_it_is_called_from(workspace, capsys, tmp_path, monkeypatch):
    from tests.conftest import git
    repo = workspace.repo_path
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "worker", str(wt))
    (wt / "src" / "net").mkdir(parents=True)
    (wt / "src" / "net" / "wire.py").write_text("w = 1\n", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "wire")
    monkeypatch.chdir(wt)
    code, out, _ = run(capsys, "-w", str(workspace.root), "tier", "app", "main..HEAD")
    assert code == 0 and out.startswith(f"(read in {wt})") and "app: seam" in out
    monkeypatch.chdir(tmp_path)
    code, out, _ = run(capsys, "-w", str(workspace.root), "tier", "app", "main..HEAD", "--at", str(wt))
    assert code == 0 and "app: seam" in out
    code, _, err = run(capsys, "-w", str(workspace.root), "tier", "app", "main..HEAD", "--at", str(tmp_path))
    assert code != 0 and "is not a checkout of app" in err


def test_steer_says_when_the_worker_has_already_reported(workspace, capsys):
    from foreman import dispatch, hooks
    workspace.task("a", status="working", writer="s", writes=["src/**"])
    code, out, _ = run(capsys, "-w", str(workspace.root), "steer", "a", "mind the gap")
    assert code == 0 and "tries to end" in out and "note:" not in out
    rd = dispatch.run_dir(workspace.load(), "a")
    (rd / hooks.RECORD).write_text('{"filed": true}', encoding="utf-8")
    assert "dispatch a --again" in run(capsys, "-w", str(workspace.root), "steer", "a", "one more")[1]


def test_dry_run_and_explain_show_model_and_effort(workspace, capsys):
    workspace.task("a", status="ready", writes=["src/**"])
    out = run(capsys, "-w", str(workspace.root), "dispatch", "a", "--dry-run")[1]
    assert "model: opus, effort: medium" in out and "--model opus" in out and "--effort medium" in out
    out = run(capsys, "-w", str(workspace.root), "explain", "--repo", "app", "--profile", "worker-small")[1]
    assert "model: sonnet, effort: medium" in out


def test_doctor_says_when_profiles_do_not_decide_the_model(workspace):
    from foreman import doctor
    assert [c.status for c in doctor.model_checks(workspace.load(), {})] == ["ok"]
    (workspace.root / "profiles" / "bare.toml").write_text('effort = "low"\n', encoding="utf-8")
    checks = doctor.model_checks(workspace.load(), {"CLAUDE_CODE_EFFORT_LEVEL": "max"})
    assert [c.status for c in checks] == ["warn", "warn"]
    assert "sets no model:" in checks[0].detail and "overrides" in checks[1].detail
