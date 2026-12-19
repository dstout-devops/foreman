"""The `foreman` command line."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path

from . import __version__, brief, doctor, ledger, perms, tier
from .config import ConfigError, Workspace, find_root, load
from .tasks import Task, TaskFormatError, parse, parse_text, write
from .workspace_init import init


class UsageError(Exception):
    pass


def _workspace(args) -> Workspace:
    root = find_root(explicit=args.workspace)
    if root is None:
        raise UsageError("no workspace: run inside one, pass --workspace, or set FOREMAN_WORKSPACE")
    return load(root)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def cmd_init(args) -> int:
    target = Path(args.path)
    name = args.name or target.resolve().name.lower()
    created = init(target, name, git=not args.no_git)
    ws = load(target.resolve())
    tasks, _ = ledger.lint(ws)
    ledger.write_board(ws, ledger.board(ws, tasks))
    print(f"workspace {name!r} created at {target.resolve()} ({len(created) + 1} files)")
    print("next: add repos/<name>.toml for each repo, then `foreman doctor`")
    return 0


def cmd_doctor(args) -> int:
    ws = None
    problems: list[str] = []
    root = find_root(explicit=args.workspace)
    if root is not None:
        try:
            ws = load(root)
        except ConfigError as e:
            problems = e.problems
    checks = doctor.run(ws)
    for c in checks:
        print(c)
    for p in problems:
        print(f"[fail] config: {p}")
    failed = problems or any(c.status == "fail" for c in checks)
    return 1 if failed else 0


def cmd_lint(args) -> int:
    ws = _workspace(args)
    tasks, findings = ledger.lint(ws)
    text = ledger.board(ws, tasks)
    if not ledger.board_is_current(ws, text):
        findings.append(ledger.Finding("warn", "board/BOARD.md", "out of date: run `foreman board`"))
    for f in findings:
        print(f)
    errors = sum(1 for f in findings if f.level == "error")
    warns = len(findings) - errors
    print(f"{len(tasks)} tasks, {len(ws.repos)} repos, {len(ws.profiles)} profiles: {errors} errors, {warns} warnings")
    return 1 if errors else 0


def cmd_board(args) -> int:
    ws = _workspace(args)
    tasks, _ = ledger.lint(ws)
    text = ledger.board(ws, tasks)
    if args.check:
        if ledger.board_is_current(ws, text):
            return 0
        print("board/BOARD.md is out of date: run `foreman board`", file=sys.stderr)
        return 1
    if args.stdout:
        sys.stdout.write(text)
    else:
        print(f"wrote {ledger.write_board(ws, text)}")
    return 0


def cmd_brief(args) -> int:
    ws = _workspace(args)
    tasks, findings = ledger.lint(ws)
    sys.stdout.write(brief.build(ws, tasks, findings))
    return 0


def cmd_tier(args) -> int:
    ws = _workspace(args)
    if args.repo not in ws.repos:
        raise UsageError(f"unknown repo {args.repo!r} (known: {', '.join(sorted(ws.repos))})")
    repo = ws.repos[args.repo]
    if args.paths:
        paths, base, head = args.paths, repo.default_branch, "HEAD"
    else:
        paths, base, head = tier.changed_paths(repo, args.rev)
    result = tier.classify(repo, paths, base, head)
    if args.json:
        print(json.dumps(result.as_dict(), indent=2))
        return 0
    print(f"{result.repo}: {result.tier}" + (f"  ->  {result.command}" if result.command else ""))
    print(f"tier map: {result.source}")
    shown = result.paths if args.verbose else result.deciding[:10]
    for p in shown:
        print(f"  {p.tier:5} {p.path}  ({p.reason})")
    if not args.verbose and len(result.deciding) > 10:
        print(f"  ... {len(result.deciding) - 10} more at {result.tier}; -v for every path")
    if not paths:
        print("  (no changed paths)")
    for w in result.warnings:
        print(f"warning: {w}")
    return 0


def cmd_explain(args) -> int:
    ws = _workspace(args)
    task_id = None
    if args.task:
        path = ws.ledger_path("tasks") / f"{args.task}.md"
        if not path.is_file():
            raise UsageError(f"no task {args.task!r} at {path}")
        task = parse(path)
        repo_name, profile, task_id = task.repo, task.meta.get("profile") or args.profile, task.id
    else:
        if not args.repo:
            raise UsageError("give a task id, or --repo (and optionally --profile)")
        repo_name, profile = args.repo, args.profile
    if repo_name not in ws.repos:
        raise UsageError(f"unknown repo {repo_name!r}")
    stack = perms.layers(ws, repo_name, profile)
    merged = perms.merge(stack)
    settings = perms.worker_settings(ws, repo_name, profile, task_id)
    if args.json:
        print(json.dumps(settings, indent=2))
        return 0
    print("Layers (lowest first; deny wins):")
    for source, _ in stack:
        print(f"  - {source}")
    for kind in perms.KINDS:
        rules = merged.rules[kind]
        print(f"\n{kind} ({len(rules)}):")
        for rule, source in rules:
            print(f"  {rule:<48} {source}")
    if merged.overridden:
        print("\nremoved by a deny:")
        for kind, rule, source in merged.overridden:
            print(f"  {kind} {rule}  ({source})")
    print("\nenv:")
    for k, v in settings["env"].items():
        print(f"  {k}={v}")
    if "model" in settings:
        print(f"\nmodel: {settings['model']}")
    return 0


def cmd_task_new(args) -> int:
    ws = _workspace(args)
    if args.repo not in ws.repos:
        raise UsageError(f"unknown repo {args.repo!r} (known: {', '.join(sorted(ws.repos))})")
    tasks_dir = ws.ledger_path("tasks")
    tasks_dir.mkdir(parents=True, exist_ok=True)
    path = tasks_dir / f"{args.id}.md"
    if path.exists():
        raise UsageError(f"{path} already exists")
    now = _now()
    meta = {"id": args.id, "title": args.title, "repo": args.repo, "status": "draft",
            "writes": args.writes or [], "depends_on": args.depends_on or [], "created": now, "updated": now}
    if args.tier:
        meta["tier"] = args.tier
    body = files("foreman").joinpath("templates", "task.md").read_text(encoding="utf-8")
    task = Task(path=path, meta=meta, body=body)
    write(task)
    parse_text(path.read_text(encoding="utf-8"), path)  # round-trip check
    print(f"created {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="foreman", description=__doc__)
    p.add_argument("--version", action="version", version=f"foreman {__version__}")
    p.add_argument("--workspace", "-w", help="workspace root (default: FOREMAN_WORKSPACE, else nearest ancestor)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a workspace from the templates")
    s.add_argument("path")
    s.add_argument("--name", help="workspace name (default: the folder name)")
    s.add_argument("--no-git", action="store_true", help="do not run git init")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("doctor", help="check this machine and workspace")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("lint", help="validate config and the task ledger")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser("board", help="regenerate board/BOARD.md")
    s.add_argument("--check", action="store_true", help="exit 1 if BOARD.md is out of date; write nothing")
    s.add_argument("--stdout", action="store_true", help="print instead of writing")
    s.set_defaults(func=cmd_board)

    s = sub.add_parser("brief", help="what a fresh coordinator session should know")
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("tier", help="which gate tier a change needs")
    s.add_argument("repo")
    s.add_argument("rev", nargs="?", help="base..head, base...head or base (default: the working tree)")
    s.add_argument("--paths", nargs="+", help="classify these repo-relative paths instead of a diff")
    s.add_argument("--json", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true", help="list every path")
    s.set_defaults(func=cmd_tier)

    s = sub.add_parser("explain", help="the permissions and env a worker would get, with their sources")
    s.add_argument("task", nargs="?")
    s.add_argument("--repo")
    s.add_argument("--profile")
    s.add_argument("--json", action="store_true", help="print the settings.json a worker would be given")
    s.set_defaults(func=cmd_explain)

    s = sub.add_parser("task", help="task files")
    tsub = s.add_subparsers(dest="task_command", required=True)
    t = tsub.add_parser("new", help="create a draft task from the template")
    t.add_argument("id")
    t.add_argument("--repo", required=True)
    t.add_argument("--title", required=True)
    t.add_argument("--writes", nargs="*")
    t.add_argument("--depends-on", nargs="*", dest="depends_on")
    t.add_argument("--tier", choices=["lint", "fast", "seam", "full"])
    t.set_defaults(func=cmd_task_new)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        print("configuration problems:", file=sys.stderr)
        for p in e.problems:
            print(f"  {p}", file=sys.stderr)
        return 2
    except (UsageError, FileExistsError, TaskFormatError, RuntimeError) as e:
        print(f"foreman: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
