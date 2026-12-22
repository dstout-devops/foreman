"""`foreman doctor`: is this machine and workspace ready for foreman?"""
from __future__ import annotations

import json
import os
from pathlib import Path

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import __version__, runner_ops, runners, sync
from .config import Workspace

# A guard that blocks when it fails (`onFailure`) needs 2.1.295; 2.1.354 is the version foreman is tested with.
MIN_CLAUDE = (2, 1, 354)


@dataclass
class Check:
    status: str  # ok | warn | fail
    name: str
    detail: str

    def __str__(self) -> str:
        return f"[{self.status:4}] {self.name}: {self.detail}"


def _version_tuple(text: str) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(g or 0) for g in m.groups()) if m else None


def spec_allows(spec: str, version: str) -> bool:
    """A comma-separated list of >=, >, <=, <, == clauses, e.g. ">=0.1,<0.2"."""
    have = _version_tuple(version)
    if have is None:
        return False
    for clause in [c.strip() for c in spec.split(",") if c.strip()]:
        m = re.match(r"^(>=|<=|==|>|<)\s*(.+)$", clause)
        if not m:
            return False
        want = _version_tuple(m.group(2))
        if want is None:
            return False
        n = max(len(have), len(want))
        a, b = have + (0,) * (n - len(have)), want + (0,) * (n - len(want))
        ok = {">=": a >= b, "<=": a <= b, "==": a == b, ">": a > b, "<": a < b}[m.group(1)]
        if not ok:
            return False
    return True


def _run(*cmd: str) -> tuple[int, str]:
    try:
        out = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return out.returncode, (out.stdout + out.stderr).strip()


def _norm(path) -> str:
    return str(path).replace("\\", "/").rstrip("/").lower()


def trusted_folders(claude_json: Path | None = None) -> set[str] | None:
    """Folders Claude Code trusts (read only from ~/.claude.json; foreman never changes trust)."""
    path = claude_json or Path.home() / ".claude.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {_norm(k) for k, v in data.get("projects", {}).items() if isinstance(v, dict)
            and v.get("hasTrustDialogAccepted")}


def trust_check(label: str, folder: Path, trusted: set[str] | None, why: str) -> Check:
    if trusted is None:
        return Check("warn", label, "could not read Claude Code's trusted folders (~/.claude.json)")
    if _norm(folder) in trusted:
        return Check("ok", label, f"{folder} is trusted")
    return Check("warn", label, f"{folder} is not trusted: {why}. Open `claude` there once and accept the prompt")


def model_checks(ws: Workspace, env) -> list[Check]:
    """Is it the profiles that decide what workers run on?"""
    out = []
    for name in sorted(ws.profiles):
        prof = ws.resolved_profile(name)
        unset = [k for k in ("model", "effort") if not prof.get(k)]
        if prof.get("role", "worker") == "worker" and unset:
            out.append(Check("warn", f"profile {name}", f"sets no {' or '.join(unset)}: its workers change when Claude "
                             "Code's default does"))
    if env.get("CLAUDE_CODE_EFFORT_LEVEL"):
        out.append(Check("warn", "effort", f"CLAUDE_CODE_EFFORT_LEVEL={env['CLAUDE_CODE_EFFORT_LEVEL']} overrides the "
                         "effort of every profile and agent: unset it"))
    return out or [Check("ok", "models", "every worker profile sets its model and effort")]


def run(ws: Workspace | None, claude_json: Path | None = None, env=None) -> list[Check]:
    checks: list[Check] = []
    py = sys.version_info
    checks.append(Check("ok" if py >= (3, 11) else "fail", "python", f"{py.major}.{py.minor}.{py.micro}"))
    checks.append(Check("ok", "engine", __version__))

    for tool in ("git", "claude", "gh"):
        if shutil.which(tool) is None:
            checks.append(Check("warn" if tool == "gh" else "fail", tool, "not on PATH"))
            continue
        code, out = _run(tool, "--version")
        if tool == "claude":
            v = _version_tuple(out)
            ok = v is not None and v >= MIN_CLAUDE
            want = ".".join(map(str, MIN_CLAUDE))
            checks.append(Check("ok" if ok else "fail", "claude", f"{out.splitlines()[0] if out else '?'} (need >= {want})"))
        else:
            checks.append(Check("ok" if code == 0 else "warn", tool, out.splitlines()[0] if out else "?"))
    if shutil.which("gh"):
        code, _ = _run("gh", "auth", "status")
        checks.append(Check("ok" if code == 0 else "warn", "gh auth", "signed in" if code == 0 else "not signed in"))

    if ws is None:
        checks.append(Check("warn", "workspace", "none found (run inside one, pass --workspace, or set FOREMAN_WORKSPACE)"))
        return checks

    spec = ws.data["engine"]
    checks.append(Check("ok" if spec_allows(spec, __version__) else "fail", "engine pin",
                        f"workspace wants {spec}, engine is {__version__}"))
    for name, repo in sorted(ws.repos.items()):
        if not repo.path.is_dir():
            hint = ": run `foreman sync` to clone it" if repo.remote else ""
            checks.append(Check("fail", f"repo {name}", f"{repo.path} does not exist{hint}"))
            continue
        if not sync.is_checkout(repo.path):
            checks.append(Check("fail", f"repo {name}", f"{repo.path} is not a git checkout"))
            continue
        origin = sync.origin_of(repo.path)
        if repo.remote and origin and not sync.same_remote(repo.remote, origin):
            checks.append(Check("warn", f"repo {name}", f"{repo.path} has origin {origin}, but "
                                f"repos/{name}.toml says {repo.remote}"))
        code, _ = _run("git", "-C", str(repo.path), "rev-parse", "--verify", "--quiet", repo.default_branch)
        detail = f"{repo.path} (from {repo.path_source}) on default branch {repo.default_branch!r}"
        if code != 0:
            checks.append(Check("warn", f"repo {name}", f"{repo.path}: branch {repo.default_branch!r} not found"))
        else:
            src = f"; tiers from {repo.override}" if repo.override else ""
            checks.append(Check("ok", f"repo {name}", detail + src))
        if not repo.tiers.get("rules"):
            checks.append(Check("warn", f"repo {name}", "no tier rules: every change gets the unknown tier"))
    checks += model_checks(ws, os.environ if env is None else env)
    trusted = trusted_folders(claude_json)
    if ws.data.get("dispatch", {}).get("add_workspace_dir", True):
        checks.append(trust_check("trust workspace", ws.root, trusted, "workers get it with --add-dir"))
    for name, repo in sorted(ws.repos.items()):
        if repo.path.is_dir():
            checks.append(trust_check(f"trust {name}", repo.path, trusted, "background workers start there"))
    checks += [Check(*line) for line in runners.doctor(ws, _run, shutil.which)]
    if runners.hosted_repos(ws):
        try:
            rt = runner_ops.runtime_for(ws, lambda cmd, env=None: _run(*cmd), shutil.which)
        except runner_ops.RunnerError:
            rt = None  # the runtime line above already says why
        if rt is not None:
            checks += [Check(*line) for line in runner_ops.image_checks(ws, rt)]
    return checks
