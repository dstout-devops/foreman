"""Compare reviewers on small changes whose defect is known, and on clean ones that must pass.

    python evals/reviewer/run.py --arm plugin/agents/reviewer.md --arm old.md@medium --runs 2 --max-usd 5

An arm is an agent file, optionally `@<effort>` in place of its own. Each run is a real `claude` session on your own
account: `--max-usd` stops starting new ones once that much is spent. A reviewer without Bash gets the packet
`foreman land check` writes; one with Bash gets what the skill gave it before packets: Brief, Validation and the range.

A seeded case counts as caught when the verdict is NEEDS_WORK and the answer matches the case's `expect`; a clean one
is right when the verdict is PASS. Answers are kept in `--out`: read the misses before believing a number.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from foreman import land  # noqa: E402
from foreman.config import load  # noqa: E402
from foreman.workspace_init import init  # noqa: E402

REPO = """path = "{path}"
default_branch = "main"
local_only = true
[tiers]
unknown = "fast"
[tiers.commands]
fast = "python -m pytest -q"
"""
TASK = """+++
id = "t"
title = "{name}"
repo = "app"
status = "review"
branch = "work"
worktree = "{worktree}"
writes = ["**"]
+++

## Brief
{brief}
## Validation
{validation}
## Report
Ran `python -m pytest -q`: passed.
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=eval", "-c", "user.email=eval@example.com",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True).stdout


def write_files(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


def build(case: dict, root: Path) -> land.Check:
    """The case as foreman would find it: a repo, the worker's worktree, a task. Returns its `land check`."""
    repo, worktree = root / "app", root / "work"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    write_files(repo, case["base"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "worktree", "add", "-q", "-b", "work", str(worktree))
    write_files(worktree, case["change"])
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "the change")
    ws = root / "ws"
    init(ws, "eval", git=False)
    (ws / "repos" / "app.toml").write_text(REPO.format(path=repo.as_posix()), encoding="utf-8")
    (ws / "board" / "tasks" / "t.md").write_text(
        TASK.format(name="a change", worktree=worktree.as_posix(), **{k: case[k] for k in ("brief", "validation")}),
        encoding="utf-8")
    return land.check(load(ws), "t", fetch=False)


def read_agent(spec: str) -> dict:
    path, _, effort = spec.partition("@")
    _, front, prompt = Path(path).read_text(encoding="utf-8").split("---\n", 2)
    meta = dict(line.split(": ", 1) for line in front.splitlines() if ": " in line)
    return {"label": spec, "prompt": prompt, "model": meta["model"], "effort": effort or meta.get("effort", "medium"),
            "tools": [t.strip() for t in meta["tools"].split(",")]}


def ask(agent: dict, case: dict, root: Path, timeout: int) -> dict:
    c = build(case, root)
    if "Bash" in agent["tools"]:
        prompt = (f"Review this change.\n\nBrief:\n{case['brief']}\nValidation:\n{case['validation']}\n"
                  f"Repo: {root / 'work'}\nDiff: `git diff main...work`")
    else:
        prompt = f"The review packet: {c.packet}"
    agents = {"reviewer": {"description": "reviewer", **{k: agent[k] for k in ("prompt", "tools", "model")}}}
    out = subprocess.run([shutil.which("claude") or "claude", "-p", prompt, "--agents", json.dumps(agents), "--agent",
                          "reviewer", "--model", agent["model"], "--effort", agent["effort"], "--setting-sources", "",
                          "--strict-mcp-config", "--allowedTools", *agent["tools"], "--output-format", "json"],
                         cwd=root, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                         timeout=timeout)
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {"is_error": True, "result": (out.stdout + out.stderr)[-2000:]}


def grade(case: dict, answer: str) -> dict:
    m = re.match(r"\W*(PASS|NEEDS_WORK)\b", answer)
    verdict = m.group(1) if m else "none"
    named = bool(case["defect"]) and bool(re.search(case["expect"], answer, re.I))
    right = verdict == "NEEDS_WORK" and named if case["defect"] else verdict == "PASS"
    return {"verdict": verdict, "named": named, "right": right}


def cases(pattern: str = "*") -> dict[str, dict]:
    return {p.stem: tomllib.loads(p.read_text(encoding="utf-8")) for p in sorted((HERE / "cases").glob(f"{pattern}.toml"))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arm", action="append", required=True, metavar="AGENT.md[@EFFORT]")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--case", default="*", help="glob over case names")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--max-usd", type=float, required=True)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--out", type=Path, required=True, help="a JSON file, one answer per line; new runs are added")
    args = ap.parse_args()
    todo = [(a, name, case, n) for n in range(args.runs) for name, case in cases(args.case).items()
            for a in map(read_agent, args.arm)]
    lock, spent, rows = threading.Lock(), [0.0], []

    def one(item) -> None:
        agent, name, case, n = item
        if spent[0] >= args.max_usd:
            return
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            try:
                got = ask(agent, case, Path(tmp).resolve() / "r", args.timeout)
            except subprocess.TimeoutExpired:
                got = {"is_error": True, "result": "timed out"}
        row = {"arm": agent["label"], "case": name, "run": n, "seeded": bool(case["defect"]),
               "error": bool(got.get("is_error")), "usd": got.get("total_cost_usd", 0.0),
               "seconds": round(got.get("duration_ms", 0) / 1000), "answer": got.get("result", "")}
        row.update(grade(case, row["answer"]))
        with lock:
            spent[0] += row["usd"]
            rows.append(row)
            with args.out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            print(f"{'ERROR' if row['error'] else 'right' if row['right'] else 'WRONG'}  {row['arm']}  {name}  "
                  f"{row['verdict']}  ${row['usd']:.2f}  {row['seconds']} s", flush=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, todo))
    print(f"\n{len(rows)} of {len(todo)} runs, ${spent[0]:.2f}")
    for arm in args.arm:
        mine = [r for r in rows if r["arm"] == arm and not r["error"]]
        seeded, clean = [r for r in mine if r["seeded"]], [r for r in mine if not r["seeded"]]
        print(f"{arm}: caught {sum(r['right'] for r in seeded)}/{len(seeded)}, "
              f"false NEEDS_WORK {sum(not r['right'] for r in clean)}/{len(clean)}, "
              f"${sum(r['usd'] for r in mine) / max(len(mine), 1):.3f} and "
              f"{sum(r['seconds'] for r in mine) / max(len(mine), 1):.0f} s a run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
