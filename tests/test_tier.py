import pytest

from foreman import tier
from tests.conftest import git


@pytest.fixture
def repo(workspace):
    return workspace.load().repos["app"]


@pytest.mark.parametrize("paths,expected", [
    (["docs/guide.md"], "lint"),
    (["README.md", "docs/x.md"], "lint"),
    (["src/a.py"], "fast"),
    (["src/net/codec.py", "docs/x.md"], "seam"),
    ([".github/workflows/ci.yml"], "full"),
    (["deps/poetry.lock"], "full"),
    # Rules are first-match-wins in file order, and "*.md" comes before "src/net/**": a note there is lint.
    (["src/net/NOTES.md"], "lint"),
])
def test_classify(repo, paths, expected):
    assert tier.classify(repo, paths).tier == expected


def test_escalate_beats_rules(repo):
    r = tier.classify_path(repo, ".github/README.md")
    assert r.tier == "full" and r.reason == "escalate: .github/**"


def test_unknown_path_warns_and_never_falls_to_lint(repo):
    result = tier.classify(repo, ["Makefile"])
    assert result.tier == "fast"
    assert result.paths[0].reason == "unknown"
    assert any("no tier rule matches" in w for w in result.warnings)


def test_empty_change_is_lint(repo):
    assert tier.classify(repo, []).tier == "lint"


def test_command_substitutes_base(repo):
    assert tier.classify(repo, ["docs/a.md"], base="abc123").command == "make lint BASE=abc123"


def test_changed_paths_from_git(workspace, repo):
    path = workspace.repo_path
    base = git(path, "rev-parse", "HEAD").strip()
    git(path, "checkout", "-q", "-b", "feature")
    (path / "src" / "net").mkdir(parents=True)
    (path / "src" / "net" / "wire.py").write_text("w = 1\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "wire")
    paths, b, h = tier.changed_paths(repo, f"{base}..feature")
    assert paths == ["src/net/wire.py"] and b == base and h == "feature"
    assert tier.classify(repo, paths, b, h).tier == "seam"
    paths, _, _ = tier.changed_paths(repo, "main")
    assert paths == ["src/net/wire.py"]


def test_changed_paths_working_tree(workspace, repo):
    (workspace.repo_path / "docs" / "new.md").write_text("n\n", encoding="utf-8")
    (workspace.repo_path / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    paths, _, head = tier.changed_paths(repo, None)
    assert paths == ["docs/new.md", "src/a.py"] and head == "WORKTREE"


def test_bad_rev_raises(repo):
    with pytest.raises(RuntimeError):
        tier.changed_paths(repo, "no-such-ref..HEAD")


def test_changed_paths_read_in_a_linked_worktree(workspace, repo, tmp_path, monkeypatch):
    path = workspace.repo_path
    wt = tmp_path / "wt"
    git(path, "worktree", "add", "-q", "-b", "worker", str(wt))
    (wt / "src" / "net").mkdir(parents=True)
    (wt / "src" / "net" / "wire.py").write_text("w = 1\n", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "wire")
    # HEAD differs per worktree: read in the main checkout, main..HEAD is empty; in the worker's, it is its commit.
    assert tier.changed_paths(repo, "main..HEAD")[0] == []
    assert tier.changed_paths(repo, "main..HEAD", wt)[0] == ["src/net/wire.py"]
    assert tier.checkout_for(repo, cwd=wt / "src") == wt / "src"
    assert tier.checkout_for(repo, cwd=tmp_path) == repo.path               # not a checkout of the repo
    assert tier.checkout_for(repo, cwd=tmp_path, task_worktree=str(wt)) == wt
    assert tier.is_worktree_of(repo, wt) and not tier.is_worktree_of(repo, tmp_path)
