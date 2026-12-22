"""Pick the gate tier a change needs from the paths it touches.

Per path: an `escalate` glob → full; else the first matching `tiers.rules` glob; else `tiers.unknown` (default
fast) with a warning, because an unmapped path means the selector is unsure and must never fall to lint silently.
The change's tier is the highest of its paths' tiers.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import globs
from .config import TIERS, Repo

RANK = {t: i for i, t in enumerate(TIERS)}


@dataclass
class PathTier:
    path: str
    tier: str
    reason: str  # "escalate: <glob>", "rule: <glob>", or "unknown"


@dataclass
class TierResult:
    repo: str
    tier: str
    paths: list[PathTier]
    command: str | None
    source: str
    warnings: list[str] = field(default_factory=list)

    @property
    def deciding(self) -> list[PathTier]:
        return [p for p in self.paths if p.tier == self.tier]

    def as_dict(self) -> dict:
        return {
            "repo": self.repo,
            "tier": self.tier,
            "command": self.command,
            "source": self.source,
            "warnings": self.warnings,
            "paths": [p.__dict__ for p in self.paths],
        }


def classify_path(repo: Repo, path: str) -> PathTier:
    hit = globs.match_any(repo.escalate, path)
    if hit:
        return PathTier(path, "full", f"escalate: {hit}")
    for rule in repo.tiers.get("rules", []):
        if globs.match(rule["glob"], path):
            return PathTier(path, rule["tier"], f"rule: {rule['glob']}")
    return PathTier(path, repo.tiers.get("unknown", "fast"), "unknown")


def command_for(repo: Repo, tier: str, base: str = "", head: str = "HEAD") -> str | None:
    template = repo.tiers.get("commands", {}).get(tier)
    return template.format(base=base or repo.default_branch, head=head) if template else None


def classify(repo: Repo, paths: list[str], base: str = "", head: str = "HEAD") -> TierResult:
    results = [classify_path(repo, p) for p in sorted(set(paths))]
    tier = max((r.tier for r in results), key=RANK.__getitem__, default="lint")
    warnings = [f"{r.path}: no tier rule matches; using {r.tier!r}" for r in results if r.reason == "unknown"]
    command = command_for(repo, tier, base, head)
    if not command and paths:
        warnings.append(f"no command configured for tier {tier!r}")
    src = repo.source_of("tiers")
    return TierResult(repo.name, tier, results, command, str(src), warnings)


def _git(repo: Repo, *args: str, at: Path | None = None) -> str:
    where = at or repo.path
    out = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {where}: {out.stderr.strip()}")
    return out.stdout


def _common_dir(where: Path) -> Path | None:
    out = subprocess.run(["git", "-C", str(where), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return Path(out.stdout.strip()).resolve()


def is_worktree_of(repo: Repo, where: Path) -> bool:
    """Whether `where` is inside the repo's main checkout or one of its linked worktrees."""
    mine, theirs = _common_dir(repo.path), _common_dir(where)
    return mine is not None and mine == theirs


def checkout_for(repo: Repo, cwd: Path | None = None, task_worktree: str | None = None) -> Path:
    """Where `foreman tier` reads HEAD and the working tree: the current directory when it is one of the repo's
    worktrees (a worker calling from its own worktree), else the calling worker's task worktree, else the repo's main
    checkout. Branch refs are shared by every worktree; HEAD and uncommitted changes are not."""
    for where in (cwd, Path(task_worktree) if task_worktree else None):
        if where is not None and where.is_dir() and is_worktree_of(repo, where):
            return where
    return repo.path


def changed_paths(repo: Repo, rev: str | None, at: Path | None = None) -> tuple[list[str], str, str]:
    """Paths changed by `rev` ("base..head", "base...head" or "base", meaning base...HEAD), or, with rev None, the
    working tree's uncommitted changes, read in the checkout `at` (default: the repo's main checkout). Returns
    (paths, base, head)."""
    if rev is None:
        paths = set()
        for line in _git(repo, "status", "--porcelain", "--untracked-files=all", at=at).splitlines():
            p = line[3:].strip()
            if " -> " in p:
                p = p.split(" -> ", 1)[1]
            paths.add(p.strip('"'))
        return sorted(paths), "HEAD", "WORKTREE"
    if "..." in rev:
        base, head = rev.split("...", 1)
    elif ".." in rev:
        base, head = rev.split("..", 1)
    else:
        base, head = rev, "HEAD"
    head = head or "HEAD"
    out = _git(repo, "diff", "--name-only", f"{base}...{head}", at=at)
    return sorted({p.strip() for p in out.splitlines() if p.strip()}), base, head
