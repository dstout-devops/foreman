"""`foreman doctor`: is this machine and workspace ready for foreman?"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from . import __version__
from .config import Workspace

MIN_CLAUDE = (2, 1, 234)  # agent view needs 2.1.139; cross-session messaging on native Windows needs 2.1.234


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


def run(ws: Workspace | None) -> list[Check]:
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
            checks.append(Check("fail", f"repo {name}", f"{repo.path} does not exist"))
            continue
        code, out = _run("git", "-C", str(repo.path), "rev-parse", "--show-toplevel")
        if code != 0:
            checks.append(Check("fail", f"repo {name}", f"{repo.path} is not a git checkout"))
            continue
        code, _ = _run("git", "-C", str(repo.path), "rev-parse", "--verify", "--quiet", repo.default_branch)
        detail = f"{repo.path} on default branch {repo.default_branch!r}"
        if code != 0:
            checks.append(Check("warn", f"repo {name}", f"{repo.path}: branch {repo.default_branch!r} not found"))
        else:
            src = f"; tiers from {repo.override}" if repo.override else ""
            checks.append(Check("ok", f"repo {name}", detail + src))
        if not repo.tiers.get("rules"):
            checks.append(Check("warn", f"repo {name}", "no tier rules: every change gets the unknown tier"))
    return checks
