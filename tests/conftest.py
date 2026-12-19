import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from foreman.config import load  # noqa: E402
from foreman.workspace_init import init  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return out.stdout


@pytest.fixture
def make_repo(tmp_path):
    """A git repo with one commit on main; returns its path."""
    def _make(name: str = "app", files: dict[str, str] | None = None) -> Path:
        repo = tmp_path / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "test")
        git(repo, "config", "commit.gpgsign", "false")
        for rel, text in (files or {"README.md": "hello\n"}).items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "init")
        return repo
    return _make


REPO_TOML = """\
path = "{path}"
default_branch = "main"
max_writers = {max_writers}
escalate = [".github/**", "*.lock"]
{extra}
[tiers]
unknown = "fast"
rules = [
  {{ glob = "docs/**", tier = "lint" }},
  {{ glob = "*.md", tier = "lint" }},
  {{ glob = "src/net/**", tier = "seam" }},
  {{ glob = "src/**", tier = "fast" }},
]

[tiers.commands]
lint = "make lint BASE={{base}}"
fast = "make test"
seam = "make test-seam"
full = "make test-all"
"""


@pytest.fixture
def workspace(tmp_path, make_repo):
    """A fresh workspace (from the real templates) with one repo `app`; returns a loader."""
    root = tmp_path / "ws"
    init(root, "test-ws", git=False)
    repo_path = make_repo("app", {"README.md": "x\n", "src/a.py": "a = 1\n", "docs/guide.md": "g\n"})

    def _write_repo(name: str = "app", path: Path = repo_path, max_writers: int = 2, extra: str = "") -> Path:
        f = root / "repos" / f"{name}.toml"
        f.write_text(REPO_TOML.format(path=path.as_posix(), max_writers=max_writers, extra=extra), encoding="utf-8")
        return f

    _write_repo()

    class Handle:
        def __init__(self):
            self.root = root
            self.repo_path = repo_path
            self.write_repo = _write_repo

        def load(self):
            return load(root)

        def task(self, tid: str, **meta) -> Path:
            meta = {"id": tid, "repo": "app", "title": f"task {tid}", "status": "ready", **meta}
            lines = ["+++"]
            for k, v in meta.items():
                if isinstance(v, list):
                    lines.append(f"{k} = [" + ", ".join(f'"{x}"' for x in v) + "]")
                else:
                    lines.append(f'{k} = "{v}"')
            lines += ["+++", "", "## Brief", "do it", "", "## Report", ""]
            p = root / "board" / "tasks" / f"{tid}.md"
            p.write_text("\n".join(lines), encoding="utf-8")
            return p

    return Handle()


@pytest.fixture
def git_ws(workspace):
    """The workspace as a git repo with everything committed."""
    root = workspace.root
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return workspace
