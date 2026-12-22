"""Run a repo's check command, in the shell its workers use.

Tier commands are written for a POSIX shell. On Windows, Claude Code runs its Bash tool in Git Bash, so a worker's
`A=1 make test && ...` works there while `cmd.exe`, Python's own choice, fails on it whatever the code is like.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path


def git_bash() -> str | None:
    """Git for Windows' bash; None elsewhere or when it is not installed. Never the `bash` on PATH: that can be WSL's."""
    if os.name != "nt":
        return None
    named = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")
    if named and Path(named).is_file():
        return named
    git = shutil.which("git")
    for up in Path(git).resolve().parents if git else ():
        if (up / "bin" / "bash.exe").is_file() and (up / "cmd" / "git.exe").is_file():
            return str(up / "bin" / "bash.exe")
    return None


def argv(command: str) -> list[str] | None:
    """The command as an argument list, or None: hand it to `shell=True`."""
    bash = git_bash()
    return [bash, "-c", command] if bash else None


def run(command: str, cwd: Path, log: Path) -> tuple[int, float]:
    """Run it in `cwd` with its output in `log`. Returns (exit code, seconds)."""
    log.parent.mkdir(parents=True, exist_ok=True)
    args = argv(command)
    start = time.monotonic()
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(args or command, shell=args is None, cwd=cwd, stdin=subprocess.DEVNULL, stdout=fh,
                              stderr=subprocess.STDOUT)
    return proc.returncode, time.monotonic() - start
