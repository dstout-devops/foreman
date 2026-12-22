"""The `foreman` command line."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path

from . import __version__, brief, dispatch, doctor, full, garden, hooks, land, ledger, ops, perms, reconcile
from . import runner_ops, runners, tier
from . import sync as sync_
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
    print("next: add repos/<name>.toml for each repo, then `foreman sync` and `foreman doctor`")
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
    findings += ops.bad_transitions(ws, tasks)
    findings += [ledger.Finding("warn", where, message) for where, message in runners.lint_warnings(ws)]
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


def _task_worktree(ws: Workspace, repo: str) -> str | None:
    """The worktree of the worker this command runs for (FOREMAN_TASK), when that task is in `repo`."""
    task_id = os.environ.get("FOREMAN_TASK")
    path = ws.ledger_path("tasks") / f"{task_id}.md" if task_id else None
    if not path or not path.is_file():
        return None
    task = parse(path)
    return task.meta.get("worktree") if task.repo == repo else None


def cmd_tier(args) -> int:
    ws = _workspace(args)
    if args.repo not in ws.repos:
        raise UsageError(f"unknown repo {args.repo!r} (known: {', '.join(sorted(ws.repos))})")
    repo = ws.repos[args.repo]
    if args.paths:
        paths, base, head = args.paths, repo.default_branch, "HEAD"
    else:
        at = Path(args.at) if args.at else tier.checkout_for(repo, Path.cwd(), _task_worktree(ws, args.repo))
        if args.at and not tier.is_worktree_of(repo, at):
            raise UsageError(f"{at} is not a checkout of {args.repo} ({repo.path})")
        paths, base, head = tier.changed_paths(repo, args.rev, at)
        if at != repo.path and not args.json:
            print(f"(read in {at})")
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
    prof = ws.resolved_profile(profile or ws.repos[repo_name].data.get("profile") or ws.default_profile)
    print("\n" + _model_line(prof.get("model"), prof.get("effort")))
    return 0


def _model_line(model: str | None, effort: str | None) -> str:
    default = "(Claude Code's default)"
    return f"model: {model or default}, effort: {effort or default}"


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


def _fields(pairs: list[str] | None) -> dict[str, str]:
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise UsageError(f"--set takes key=value, got {pair!r}")
        k, v = pair.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def cmd_task_set(args) -> int:
    ws = _workspace(args)
    fields = _fields(args.set)
    if args.blocked_on:
        fields["blocked_on"] = args.blocked_on
    task, old = ops.set_task(ws, args.id, args.status, fields, args.unset, args.force)
    _, findings = ledger.lint(ws)
    mine = [f for f in findings if f.where == f"tasks/{task.path.name}"]
    change = f"{old} -> {task.status}" if old != task.status else task.status
    print(f"{task.id}: {change}")
    for f in mine:
        print(f)
    return 1 if any(f.level == "error" for f in mine) else 0


def cmd_plan_new(args) -> int:
    ws = _workspace(args)
    print(f"created {ops.new_plan(ws, args.slug, args.title)}")
    return 0


def cmd_plan_done(args) -> int:
    ws = _workspace(args)
    print(f"moved to {ops.complete_plan(ws, args.slug, args.force)}")
    return 0


def cmd_decision_new(args) -> int:
    ws = _workspace(args)
    path = ops.new_decision(ws, args.slug, args.title, args.supersedes, args.repos)
    print(f"created {path}")
    for old in args.supersedes or []:
        print(f"marked {old} superseded by {path.stem}")
    return 0


def cmd_commit(args) -> int:
    ws = _workspace(args)
    if args.check:
        changed = ops.dirty(ws)
        for c in changed:
            print(c)
        return 1 if changed else 0
    sha = ops.commit(ws, args.message, push=args.push, allow_errors=args.allow_errors)
    print(f"committed {sha}" + (" and pushed" if args.push else "") if sha else "nothing to commit")
    return 0


def cmd_rotate(args) -> int:
    """Close a coordinator session: the handoff must be rewritten, then everything is committed."""
    ws = _workspace(args)
    handoff = ws.ledger_path("handoff")
    rel = handoff.relative_to(ws.root).as_posix()
    if ops.is_git(ws) and rel not in ops.dirty(ws) and not args.force:
        raise UsageError(f"{rel} is unchanged since the last commit: write the handoff first (or --force)")
    sha = ops.commit(ws, args.message or "rotate: hand off", push=args.push)
    print(f"committed {sha}" if sha else "nothing to commit")
    print("Now start fresh: /clear here (the SessionStart hook re-injects the brief), or open a new session in "
          f"{ws.root}.")
    return 0


def cmd_sync(args) -> int:
    ws = _workspace(args)
    try:
        results = sync_.sync(ws, args.repos or None, fetch=not args.no_fetch)
    except ValueError as e:
        raise UsageError(str(e))
    if args.json:
        print(json.dumps([r.as_dict() for r in results], indent=2))
    else:
        for r in results:
            print(r)
        if not results:
            print("no repos: add repos/<name>.toml")
    return 0 if all(r.ok for r in results) else 1


def cmd_runners_check(args) -> int:
    ws = _workspace(args)
    try:
        jobs, notes = runners.check(ws, args.repos or None)
    except ValueError as e:
        raise UsageError(str(e))
    bad = [j for j in jobs if j.kind == "unmatched"]
    if args.json:
        print(json.dumps({"jobs": [j.as_dict() for j in jobs], "notes": notes}, indent=2))
    else:
        for j in jobs:
            print(j)
        for n in notes:
            print(n)
        if jobs:
            counts = {k: sum(1 for j in jobs if j.kind == k) for k in ("pool", "hosted", "unmatched", "unreadable")}
            print(", ".join(f"{v} {k}" for k, v in counts.items()))
    return 1 if bad else 0


def cmd_runners(args) -> int:
    ws = _workspace(args)
    if args.runners_cmd == "route":
        for line in runner_ops.route(ws, args.repo, args.target, env=args.env, yes=args.yes):
            print(line)
        return 0
    if args.runners_cmd == "workflows":
        for line in runner_ops.workflows(ws, args.repo, env=args.env, open_pr=args.open, only=args.file or None):
            print(line)
        return 0
    if not runners.host(ws).enabled:
        print("this machine hosts no runners (no `host = true` under [runners] in .foreman/local.toml)")
        return 0
    what = args.runners_cmd
    if what == "watch":
        stop_file = (ws.shared or ws.root) / ".foreman" / "run" / "RUNNERS_STOP"
        interval = args.interval or ws.data.get("reconcile", {}).get("interval_s", 60)
        print(f"keeping runner pools filled every {interval}s; stop with Ctrl-C or by creating {stop_file}")
        try:
            runner_ops.watch(lambda: _workspace(args), interval, stop_file)
        except KeyboardInterrupt:
            pass
        return 0
    rt = runner_ops.runtime_for(ws)
    if what == "build":
        results = runner_ops.build(ws, rt, args.envs or None)
        for name, code in results:
            print(f"{name}: {'ok' if code == 0 else f'failed (exit {code})'}")
        if not results:
            print("no environment to build: no hosted repo has pools")
        return 0 if all(code == 0 for _, code in results) else 1
    if what == "status":
        s = runner_ops.status(ws, rt, names=args.repos or None)
        print(json.dumps(s, indent=2) if args.json else "\n".join(runner_ops.status_lines(s)))
        return 0
    if what == "up":
        lines, ok = runner_ops.up(ws, rt, names=args.repos or None, dry_run=args.dry_run)
        for line in lines:
            print(line)
        return 0 if ok else 1
    if what == "down":
        lines = runner_ops.down(ws, rt, names=args.repos or None, now=args.now, volumes=args.volumes)
    else:
        lines = runner_ops.prune(ws, rt, names=args.repos or None, dry_run=args.dry_run)
        lines = lines or ["nothing to prune"]
    for line in lines:
        print(line)
    return 0


def cmd_garden(args) -> int:
    ws = _workspace(args)
    items = garden.run(ws, stale_days=args.stale_days)
    if args.json:
        print(json.dumps([i.as_dict() for i in items], indent=2))
    else:
        for i in items:
            print(i)
        print(f"{len(items)} items" if items else "nothing to tend")
    return 0


def cmd_dispatch(args) -> int:
    ws = _workspace(args)
    if args.dry_run:
        p = dispatch.plan(ws, args.id, again=args.again)
        if args.json:
            print(json.dumps({**p.as_dict(), "findings": [str(f) for f in p.findings]}, indent=2))
        else:
            print(f"{p.task.id}: profile {p.profile}, session {p.session_name}, branch {p.branch}")
            print(f"  worktree {p.worktree}")
            print(f"  lease until {p.lease_until}")
            print("  " + _model_line(p.model, p.effort))
            print("  argv: " + " ".join(a if " " not in a else repr(a[:60] + "...") for a in p.argv))
            for f in p.findings:
                print(f"  {f}")
            print("would dispatch" if not any(f.level == "error" for f in p.findings) else "would refuse")
        return 1 if any(f.level == "error" for f in p.findings) else 0
    p = dispatch.dispatch(ws, args.id, commit=not args.no_commit, again=args.again)
    print(f"{p.task.id}: working in background session {p.task.meta.get('session')} ({p.session_name})")
    print(f"  worktree {p.worktree} on {p.branch}; follow with `claude logs {p.session_name}`")
    return 0


def cmd_steer(args) -> int:
    ws = _workspace(args)
    if (hooks.read_record(dispatch.run_dir(ws, args.id)) or {}).get("filed"):
        print(f"note: {args.id}'s worker has filed its Report. If its turn has ended it will not see this: use "
              f"`foreman dispatch {args.id} --again`, or `claude attach` to it")
    print(f"wrote {dispatch.steer(ws, args.id, args.message)}: the worker sees it after its next tool call, or when it "
          "tries to end")
    return 0


def cmd_stop(args) -> int:
    ws = _workspace(args)
    print(f"wrote {dispatch.stop(ws, args.id, args.reason)}: the worker's next tool call is refused except its Report")
    return 0


def _print_check(c) -> None:
    t = c.tier
    print(f"{c.task.id}: {len(c.paths)} paths changed against {c.base}; tier {t.tier if t else '?'}"
          + (f"  ->  {t.command}" if t and t.command else ""))
    for f in c.findings:
        print(f"  {f}")
    if c.ok:
        gap = land.unverified(c)
        print(f"  verified: {f'no, {gap}' if gap else f'`{c.command}` passed at {c.tip[:10]}'}")
        print(f"  for the reviewer: {c.packet}")
    print("ok to review" if c.ok else "not ready")


def cmd_land(args) -> int:
    ws = _workspace(args)
    if args.land_command == "check":
        c = land.check(ws, args.id, fetch=not args.no_fetch)
        _print_check(c)
        if c.ok and args.mark_review:
            land.mark_review(ws, args.id)
            print(f"{args.id}: -> review")
        return 0 if c.ok else 1
    if args.land_command == "verify":
        c, log = land.verify(ws, args.id, fetch=not args.no_fetch)
        code, seconds = c.task.meta["verified_exit"], c.task.meta["verified_seconds"]
        print(f"{args.id}: `{c.command}` {'passed' if code == 0 else f'FAILED (exit {code})'} at {c.tip[:10]} in "
              f"{seconds} s; log: {log}")
        if code != 0:
            print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]))
        return 0 if code == 0 else 1
    if args.land_command == "review":
        print(f"{args.id}: {land.record_review(ws, args.id, args.verdict)}")
        return 0
    if args.land_command == "open":
        print(land.open_pr(ws, args.id, waive=args.unverified))
        return 0
    told = land.done(ws, args.id, force=args.force)
    print(f"{args.id}: done" + (f"; told {', '.join(told)}" if told else ""))
    return 0


def cmd_reconcile(args) -> int:
    if args.reconcile_command == "watch":
        ws = _workspace(args)
        stop_file = ws.root / ".foreman" / "run" / "RECONCILE_STOP"
        interval = args.interval or ws.data.get("reconcile", {}).get("interval_s", 60)
        print(f"reconciling {ws.root} every {interval}s; stop with Ctrl-C or by creating {stop_file}")
        try:
            reconcile.watch(lambda: _workspace(args), interval, stop_file, extra=runner_ops.pass_lines)
        except KeyboardInterrupt:
            pass
        return 0
    ws = _workspace(args)
    agents = json.loads(Path(args.agents).read_text(encoding="utf-8")) if args.agents else None
    t = reconcile.tick(ws, agents=agents, dispatch_ready=True if args.dispatch else None,
                       run_full=True if args.run_full else None, commit=not args.no_commit)
    if args.json:
        print(json.dumps({"actions": t.actions, "notes": t.notes, "committed": t.committed}, indent=2))
        return 0
    for line in t.actions:
        print(line)
    for line in t.notes:
        print(f"note: {line}")
    if not t.actions and not t.notes:
        print("nothing to do")
    if t.committed:
        print(f"committed {t.committed}")
    return 0


def cmd_full(args) -> int:
    ws = _workspace(args)
    if args.due:
        why = full.due(ws, args.repo)
        print(f"{args.repo}: due ({why})" if why else f"{args.repo}: not due")
        return 0
    r = full.run(ws, args.repo, ref=args.ref, create=args.create, do_bisect=not args.no_bisect,
                 commit=not args.no_commit)
    print(f"{r.repo} {r.sha[:10]}: {'green' if r.green else 'RED'} in {r.seconds:.0f}s; log {r.log}")
    if r.culprit:
        print(f"  first bad commit: {r.culprit}")
    if r.task:
        print(f"  raised task {r.task}")
    return 0 if r.green else 1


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

    s = sub.add_parser("sync", help="clone the repos that are missing and fetch the rest (never touches a working tree)")
    s.add_argument("repos", nargs="*", help="repo names (default: all)")
    s.add_argument("--no-fetch", action="store_true", dest="no_fetch", help="only clone what is missing")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sync)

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
    s.add_argument("--paths", nargs="+", action="extend", help="classify these repo-relative paths instead of a diff")
    s.add_argument("--at", help="read HEAD and the working tree in this checkout of the repo (default: the current "
                                "directory if it is one, else the calling worker's worktree, else the main checkout)")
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
    t.add_argument("--writes", nargs="*", action="extend")
    t.add_argument("--depends-on", nargs="*", action="extend", dest="depends_on")
    t.add_argument("--tier", choices=["lint", "fast", "seam", "full"])
    t.set_defaults(func=cmd_task_new)

    t = tsub.add_parser("set", help="change a task's status or fields (transitions are checked)")
    t.add_argument("id")
    t.add_argument("--status", choices=list(ops.TRANSITIONS))
    t.add_argument("--blocked-on", dest="blocked_on")
    t.add_argument("--set", nargs="+", action="extend", metavar="KEY=VALUE", help="fields; lists are comma separated")
    t.add_argument("--unset", nargs="+", action="extend", metavar="KEY")
    t.add_argument("--force", action="store_true", help="allow a transition or missing field the rules refuse")
    t.set_defaults(func=cmd_task_set)

    s = sub.add_parser("plan", help="execution plans")
    psub = s.add_subparsers(dest="plan_command", required=True)
    t = psub.add_parser("new", help="a new plan in plans/active/ from the template")
    t.add_argument("slug")
    t.add_argument("--title", required=True)
    t.set_defaults(func=cmd_plan_new)
    t = psub.add_parser("done", help="move a plan to plans/completed/ once its tasks are done or dropped")
    t.add_argument("slug")
    t.add_argument("--force", action="store_true")
    t.set_defaults(func=cmd_plan_done)

    s = sub.add_parser("decision", help="decision records")
    dsub = s.add_subparsers(dest="decision_command", required=True)
    t = dsub.add_parser("new", help="a new decision record (decisions/YYYY-MM-DD-<slug>.md)")
    t.add_argument("slug")
    t.add_argument("--title", required=True)
    t.add_argument("--supersedes", nargs="+", action="extend", metavar="DECISION", help="earlier decisions (file stems) it replaces")
    t.add_argument("--repos", nargs="+", action="extend")
    t.set_defaults(func=cmd_decision_new)

    s = sub.add_parser("commit", help="regenerate the board, lint, and commit the workspace")
    s.add_argument("-m", "--message", default="ledger: update")
    s.add_argument("--push", action="store_true")
    s.add_argument("--allow-errors", action="store_true", dest="allow_errors")
    s.add_argument("--check", action="store_true", help="list uncommitted paths; exit 1 if any")
    s.set_defaults(func=cmd_commit)

    s = sub.add_parser("rotate", help="commit a rewritten handoff so a fresh coordinator can take over")
    s.add_argument("-m", "--message")
    s.add_argument("--push", action="store_true")
    s.add_argument("--force", action="store_true", help="commit even if the handoff was not rewritten")
    s.set_defaults(func=cmd_rotate)

    s = sub.add_parser("runners", help="self-hosted Actions runners (docs/runners.md)")
    nsub = s.add_subparsers(dest="runners_cmd", required=True)
    t = nsub.add_parser("check", help="each workflow job's runs-on against the repo's pools (reads only)")
    t.add_argument("repos", nargs="*", help="repos to check (default: every repo with pools)")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_runners_check)
    t = nsub.add_parser("build", help="build or pull each environment's image in this machine's runtime")
    t.add_argument("envs", nargs="*", help="environments (default: those the hosted repos' pools use)")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("status", help="per pool: wanted, idle, busy, short and why (reads only)")
    t.add_argument("repos", nargs="*")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("up", help="one pass: start the runners the pools want, stop idle ones above count")
    t.add_argument("repos", nargs="*", help="repos (default: every hosted repo not taken down); naming one ends its down")
    t.add_argument("--dry-run", action="store_true", help="print what would start and stop")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("down", help="stop idle runners and remove their registrations; up skips the repo until named")
    t.add_argument("repos", nargs="*")
    t.add_argument("--now", action="store_true", help="also stop runners that have a job (the job fails)")
    t.add_argument("--volumes", action="store_true", help="also remove the repo's cache volumes")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("watch", help="up every [reconcile] interval_s seconds: starts the next runner after each job")
    t.add_argument("--interval", type=int)
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("route", help="point a pool's jobs at local runners or back at the hosted one (a repo variable)")
    t.add_argument("repo")
    t.add_argument("target", choices=["local", "hosted"])
    t.add_argument("--env", help="which pool, when the repo has several")
    t.add_argument("--yes", action="store_true", help="change the repository's variable; without it, only say what would change")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("workflows", help="prepare the runs-on change on a branch; --open pushes it and opens a PR")
    t.add_argument("repo")
    t.add_argument("--env", help="which pool, when two share a hosted label")
    t.add_argument("--file", action="append", metavar="NAME",
                   help="rewrite only this workflow file (its name in .github/workflows; repeatable)")
    t.add_argument("--open", action="store_true", help="push the branch and open a pull request (never merges)")
    t.set_defaults(func=cmd_runners)
    t = nsub.add_parser("prune", help="remove offline registrations and containers that lost theirs")
    t.add_argument("repos", nargs="*")
    t.add_argument("--dry-run", action="store_true")
    t.set_defaults(func=cmd_runners)

    s = sub.add_parser("garden", help="report stale tasks, leases, orphan worktrees, finished plans (changes nothing)")
    s.add_argument("--stale-days", type=int, default=garden.STALE_DAYS, dest="stale_days")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_garden)

    s = sub.add_parser("dispatch", help="start a ready task in a background worker session")
    s.add_argument("id")
    s.add_argument("--dry-run", action="store_true", dest="dry_run", help="show what would run; change nothing")
    s.add_argument("--json", action="store_true")
    s.add_argument("--no-commit", action="store_true", dest="no_commit")
    s.add_argument("--again", action="store_true",
                   help="continue a blocked, working or review task whose worker has ended: a new round on a new "
                        "worktree and branch cut from the task's current branch")
    s.set_defaults(func=cmd_dispatch)

    s = sub.add_parser("steer", help="tell a running worker something (it sees it after its next tool call, or when it tries to end)")
    s.add_argument("id")
    s.add_argument("message")
    s.set_defaults(func=cmd_steer)

    s = sub.add_parser("stop", help="ask a worker to stop: it may only write its Report")
    s.add_argument("id")
    s.add_argument("--reason", default="stopped by the coordinator")
    s.set_defaults(func=cmd_stop)

    s = sub.add_parser("land", help="check a worker's branch, open its PR, close it once merged")
    lsub = s.add_subparsers(dest="land_command", required=True)
    t = lsub.add_parser("check", help="branch, scope, tier, conflicts, Report; writes the reviewer's packet")
    t.add_argument("id")
    t.add_argument("--no-fetch", action="store_true", dest="no_fetch")
    t.add_argument("--mark-review", action="store_true", dest="mark_review", help="move working -> review if ok")
    t.set_defaults(func=cmd_land)
    t = lsub.add_parser("review", help="record the reviewer's verdict on the task, with the model that did the work")
    t.add_argument("id")
    t.add_argument("verdict", choices=land.VERDICTS)
    t.set_defaults(func=cmd_land)
    t = lsub.add_parser("verify", help="run the tier's command in the worker's worktree and record the result")
    t.add_argument("id")
    t.add_argument("--no-fetch", action="store_true", dest="no_fetch")
    t.set_defaults(func=cmd_land)
    t = lsub.add_parser("open", help="push the branch and open a PR (never merges); needs a green `land verify`")
    t.add_argument("id")
    t.add_argument("--unverified", metavar="WHY", help="open it without one; the PR says why")
    t.set_defaults(func=cmd_land)
    t = lsub.add_parser("done", help="once merged: done, and tell in-flight siblings what landed")
    t.add_argument("id")
    t.add_argument("--force", action="store_true")
    t.set_defaults(func=cmd_land)

    s = sub.add_parser("reconcile", help="bookkeeping between the ledger and live worker sessions")
    rsub = s.add_subparsers(dest="reconcile_command", required=True)
    t = rsub.add_parser("tick", help="one pass: leases, finished or stuck workers, shared failures, board, commit")
    t.add_argument("--dispatch", action="store_true", help="also start ready tasks that fit (else [reconcile] auto_dispatch)")
    t.add_argument("--run-full", action="store_true", dest="run_full", help="also run due full tiers")
    t.add_argument("--agents", help="read sessions from this JSON file instead of `claude agents --json --all`")
    t.add_argument("--no-commit", action="store_true", dest="no_commit")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_reconcile)
    t = rsub.add_parser("watch", help="tick every [reconcile] interval_s seconds")
    t.add_argument("--interval", type=int)
    t.set_defaults(func=cmd_reconcile)

    s = sub.add_parser("full", help="run a repo's full tier in its dedicated checkout; red raises a task")
    s.add_argument("repo")
    s.add_argument("--ref", help="test this ref (e.g. a branch before merge) instead of the default branch")
    s.add_argument("--create", action="store_true", help="add the [full] checkout as a worktree if missing")
    s.add_argument("--no-bisect", action="store_true", dest="no_bisect")
    s.add_argument("--no-commit", action="store_true", dest="no_commit")
    s.add_argument("--due", action="store_true", help="only say whether a run is due")
    s.set_defaults(func=cmd_full)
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
    except (UsageError, ops.OpError, dispatch.DispatchError, land.LandError, full.FullError, runner_ops.RunnerError, FileExistsError, TaskFormatError, RuntimeError) as e:
        print(f"foreman: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
