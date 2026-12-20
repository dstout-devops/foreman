"""Repos by remote: where a checkout is resolved from, .foreman/local.toml, worktrees of the workspace, and
`foreman sync`."""
import json

import pytest

from foreman import doctor, hooks, schema
from foreman.cli import main
from foreman.config import ConfigError, load, shared_root
from foreman.sync import remote_key, same_remote, sync
from tests.conftest import git

REMOTE_ONLY = 'remote = "{remote}"\ndefault_branch = "main"\n'


def write_repo(root, name, text):
    (root / "repos" / f"{name}.toml").write_text(text, encoding="utf-8")


def test_remote_without_path_defaults_to_managed_checkout(workspace, make_repo):
    lib = make_repo("lib-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=lib.as_posix()))
    ws = workspace.load()
    repo = ws.repos["lib"]
    assert repo.path == (workspace.root / ".foreman" / "repos" / "lib").resolve()
    assert repo.remote == lib.as_posix() and "default" in repo.path_source
    assert any("lib.toml" in w and "foreman sync" in w for w in ws.warnings)


def test_neither_path_nor_remote_is_an_error(workspace):
    write_repo(workspace.root, "nothing", 'default_branch = "main"\n')
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("nothing.toml: needs `remote`" in p for p in e.value.problems)


def test_repos_dir_from_workspace_then_local(workspace, make_repo, tmp_path):
    lib = make_repo("lib-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=lib.as_posix()))
    ws_toml = workspace.root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace('description = ""', 'repos_dir = "../shared"'),
                       encoding="utf-8")
    assert workspace.load().repos["lib"].path == (tmp_path / "shared" / "lib").resolve()
    local = workspace.root / ".foreman" / "local.toml"
    local.parent.mkdir(exist_ok=True)
    local.write_text(f'repos_dir = "{(tmp_path / "mine").as_posix()}"\n', encoding="utf-8")
    repo = workspace.load().repos["lib"]
    assert repo.path == tmp_path / "mine" / "lib" and "local.toml" in repo.path_source


def test_local_path_wins_over_the_repo_file(workspace, make_repo):
    elsewhere = make_repo("elsewhere")
    local = workspace.root / ".foreman" / "local.toml"
    local.parent.mkdir(exist_ok=True)
    local.write_text(f'[repos.app]\npath = "{elsewhere.as_posix()}"\n', encoding="utf-8")
    repo = workspace.load().repos["app"]
    assert repo.path == elsewhere and repo.path_source == ".foreman/local.toml"


def test_local_file_is_validated(workspace):
    local = workspace.root / ".foreman" / "local.toml"
    local.parent.mkdir(exist_ok=True)
    local.write_text('colour = "red"\n[repos.ghost]\npath = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("local.toml" in p and "unknown key 'colour'" in p for p in e.value.problems)
    local.write_text('[repos.ghost]\npath = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("repos.ghost is not a repo" in p for p in e.value.problems)
    assert schema.validate({"repos": {"app": {}}}, "local")


def test_worktree_of_the_workspace_shares_checkouts_and_local_file(git_ws, make_repo, tmp_path):
    root = git_ws.root
    (root / ".gitignore").write_text(".foreman/\n", encoding="utf-8")
    write_repo(root, "sib", 'path = "../sib"\n')
    lib = make_repo("lib-origin")
    write_repo(root, "lib", REMOTE_ONLY.format(remote=lib.as_posix()))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "repos")
    (root / ".foreman").mkdir(exist_ok=True)
    (root / ".foreman" / "local.toml").write_text(f'[repos.app]\npath = "{git_ws.repo_path.as_posix()}"\n',
                                                  encoding="utf-8")
    linked = root / ".claude" / "worktrees" / "session"
    git(root, "worktree", "add", "-q", str(linked), "-b", "session")
    assert shared_root(linked.resolve()) == root.resolve()
    assert shared_root(root.resolve()) == root.resolve()
    ws = load(linked.resolve())
    assert ws.root == linked.resolve() and ws.shared == root.resolve()
    assert ws.repos["sib"].path == (tmp_path / "sib").resolve()            # relative to the main checkout
    assert ws.repos["lib"].path == (root / ".foreman" / "repos" / "lib").resolve()
    assert ws.repos["app"].path == git_ws.repo_path                         # the main checkout's local.toml


def test_remote_key_ignores_transport():
    same = ["https://github.com/Me/App.git", "https://github.com/me/app/", "git@github.com:me/app.git",
            "ssh://git@github.com/me/app", "ssh://git@github.com:22/me/app.git", "https://user@github.com/me/app"]
    assert len({remote_key(u) for u in same}) == 1
    assert not same_remote("https://github.com/me/app", "https://github.com/me/other")
    assert not same_remote("https://github.com/me/app", "https://example.com/me/app")
    assert same_remote("C:/git/app", "C:\\git\\app\\")


def test_sync_clones_missing_then_fetches(workspace, make_repo, capsys):
    origin = make_repo("lib-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=origin.as_posix()))
    ws = workspace.load()
    first = {r.repo: r for r in sync(ws)}
    assert first["lib"].action == "cloned"
    assert first["app"].action == "present"                                 # no remote: nothing to fetch
    checkout = ws.repos["lib"].path
    assert (checkout / "README.md").is_file()
    assert not workspace.load().warnings

    (checkout / "README.md").write_text("mine, uncommitted\n", encoding="utf-8")
    (origin / "new.txt").write_text("n\n", encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "more")
    tip = git(origin, "rev-parse", "HEAD").strip()
    code = main(["-w", str(workspace.root), "sync", "lib", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and [r["action"] for r in out] == ["fetched"]
    assert git(checkout, "rev-parse", "origin/main").strip() == tip         # fetched...
    assert git(checkout, "rev-parse", "HEAD").strip() != tip                # ...and nothing else moved
    assert (checkout / "README.md").read_text(encoding="utf-8") == "mine, uncommitted\n"
    assert not (checkout / "new.txt").exists()


def test_sync_no_fetch_and_unknown_repo(workspace, make_repo, capsys):
    origin = make_repo("lib-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=origin.as_posix()))
    w = str(workspace.root)
    assert main(["-w", w, "sync", "--no-fetch"]) == 0
    assert "cloned" in capsys.readouterr().out
    assert main(["-w", w, "sync", "--no-fetch"]) == 0
    assert "present" in capsys.readouterr().out
    assert main(["-w", w, "sync", "nope"]) == 2
    assert "unknown repo nope" in capsys.readouterr().err


def test_sync_refuses_a_checkout_of_another_repository(workspace, make_repo, capsys):
    origin, other = make_repo("lib-origin"), make_repo("other-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=origin.as_posix()))
    ws = workspace.load()
    git(workspace.root, "clone", "-q", other.as_posix(), str(ws.repos["lib"].path))
    assert main(["-w", str(workspace.root), "sync", "lib"]) == 1
    assert "mismatch" in capsys.readouterr().out
    checks = [c for c in doctor.run(ws, claude_json=workspace.root / "none.json") if c.name == "repo lib"]
    assert any(c.status == "warn" and "has origin" in c.detail for c in checks)


def test_sync_failures(workspace, make_repo, tmp_path):
    write_repo(workspace.root, "gone", f'path = "{(tmp_path / "gone").as_posix()}"\nlocal_only = true\n')
    write_repo(workspace.root, "bad", REMOTE_ONLY.format(remote=(tmp_path / "no-such-remote").as_posix()))
    write_repo(workspace.root, "notgit", REMOTE_ONLY.format(remote=make_repo("x-origin").as_posix()))
    ws = workspace.load()
    (ws.repos["notgit"].path).mkdir(parents=True)
    (ws.repos["notgit"].path / "file.txt").write_text("not a repo\n", encoding="utf-8")
    got = {r.repo: r for r in sync(ws)}
    assert got["gone"].action == "failed" and "local_only" in got["gone"].detail
    assert got["bad"].action == "failed" and "git clone" in got["bad"].detail
    assert got["notgit"].action == "failed" and "not a git checkout" in got["notgit"].detail
    assert not ws.repos["bad"].path.exists() or not any(ws.repos["bad"].path.iterdir())


def test_doctor_points_at_sync_and_names_the_source(workspace, make_repo):
    origin = make_repo("lib-origin")
    write_repo(workspace.root, "lib", REMOTE_ONLY.format(remote=origin.as_posix()))
    ws = workspace.load()
    none = workspace.root / "none.json"
    assert any(c.status == "fail" and "foreman sync" in c.detail for c in doctor.run(ws, claude_json=none))
    sync(ws)
    lib = [c for c in doctor.run(ws, claude_json=none) if c.name == "repo lib"]
    assert lib and lib[0].status == "ok" and "default .foreman/repos" in lib[0].detail


def test_a_managed_checkout_is_not_a_coordinator_session(git_ws, make_repo):
    origin = make_repo("lib-origin")
    write_repo(git_ws.root, "lib", REMOTE_ONLY.format(remote=origin.as_posix()))
    ws = git_ws.load()
    sync(ws, ["lib"])
    inside = ws.repos["lib"].path
    assert hooks._workspace_for({"cwd": str(inside)}) is None
    assert hooks._workspace_for({"cwd": str(git_ws.root)}) == git_ws.root.resolve()
    assert hooks._workspace_for({"cwd": str(git_ws.root / "board")}) == git_ws.root.resolve()
