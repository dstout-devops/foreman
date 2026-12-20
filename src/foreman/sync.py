"""`foreman sync`: make every coordinated repo's checkout exist and know its remote's latest commits.

A repo is identified by its `remote`; `path` only says where this machine keeps it. Sync clones what is missing and
fetches what is there. It never touches a working tree, a branch or a stash: a checkout the owner is working in is
as safe after a sync as before it.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Repo, Workspace

FAILED = ("failed", "mismatch")


@dataclass
class Result:
    repo: str
    action: str  # cloned | fetched | present | failed | mismatch
    detail: str

    @property
    def ok(self) -> bool:
        return self.action not in FAILED

    def as_dict(self) -> dict:
        return {"repo": self.repo, "action": self.action, "detail": self.detail}

    def __str__(self) -> str:
        return f"{self.action:8} {self.repo}: {self.detail}"


_SCP = re.compile(r"^(?:[\w.-]+@)?([\w.-]+):(?!/)(.+)$")  # git@host:owner/name


def remote_key(url: str) -> str:
    """A remote URL reduced to what identifies the repository, so https, ssh and scp forms of one remote compare
    equal: host and path, lower case, no scheme, user, port, `.git` or trailing slash. A local path stays a path."""
    u = url.strip().replace("\\", "/")
    m = None if re.match(r"^[A-Za-z]:/", u) else _SCP.match(u)
    if m:
        u = f"{m.group(1)}/{m.group(2)}"
    else:
        u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u, flags=re.I)
        u = re.sub(r"^[^/@]+@", "", u)
        u = re.sub(r"^([\w.-]+):\d+/", r"\1/", u)
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u.rstrip("/").lower()


def same_remote(a: str, b: str) -> bool:
    return remote_key(a) == remote_key(b)


def _git(*args: str, run=subprocess.run) -> tuple[int, str]:
    out = run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    return out.returncode, ((out.stdout or "") + (out.stderr or "")).strip()


def _same_dir(a: str, b: Path) -> bool:
    try:
        return Path(a).resolve() == b.resolve()
    except OSError:
        return False


def is_checkout(path: Path, run=subprocess.run) -> bool:
    """True when `path` is the top of a git checkout (not merely a folder inside one, such as the workspace)."""
    code, out = _git("-C", str(path), "rev-parse", "--show-toplevel", run=run)
    return code == 0 and _same_dir(out.splitlines()[-1] if out else "", path)


def origin_of(path: Path, run=subprocess.run) -> str | None:
    code, out = _git("-C", str(path), "remote", "get-url", "origin", run=run)
    return out if code == 0 and out else None


def sync_repo(repo: Repo, fetch: bool = True, run=subprocess.run) -> Result:
    path, remote = repo.path, repo.remote
    empty = path.is_dir() and not any(path.iterdir())
    if not path.exists() or empty:
        if not remote:
            why = "it is local_only" if repo.data.get("local_only") else "its repos file names no remote"
            return Result(repo.name, "failed", f"no checkout at {path}, and {why}")
        path.parent.mkdir(parents=True, exist_ok=True)
        code, out = _git("clone", "--", remote, str(path), run=run)
        if code != 0:
            return Result(repo.name, "failed", f"git clone {remote}: {out[-400:]}")
        return Result(repo.name, "cloned", f"{remote} -> {path}")
    if not is_checkout(path, run=run):
        return Result(repo.name, "failed", f"{path} exists and is not a git checkout: move it away, or set `path`")
    origin = origin_of(path, run=run)
    if remote and origin and not same_remote(remote, origin):
        return Result(repo.name, "mismatch", f"{path} has origin {origin}, but repos/{repo.name}.toml says {remote}: "
                      "not fetched")
    if not origin or repo.data.get("local_only"):
        return Result(repo.name, "present", f"{path} (no remote to fetch)")
    if not fetch:
        return Result(repo.name, "present", str(path))
    code, out = _git("-C", str(path), "fetch", "--prune", "origin", run=run)
    if code != 0:
        return Result(repo.name, "failed", f"git fetch in {path}: {out[-400:]}")
    return Result(repo.name, "fetched", str(path))


def sync(ws: Workspace, names: list[str] | None = None, fetch: bool = True, run=subprocess.run) -> list[Result]:
    unknown = [n for n in names or [] if n not in ws.repos]
    if unknown:
        raise ValueError(f"unknown repo {', '.join(unknown)} (known: {', '.join(sorted(ws.repos)) or 'none'})")
    return [sync_repo(ws.repos[n], fetch=fetch, run=run) for n in (names or sorted(ws.repos))]
