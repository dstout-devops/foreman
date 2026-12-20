"""Load and validate a workspace: workspace.toml, repos/*.toml, profiles/*.toml, each repo's optional
.foreman/repo.toml override, and this machine's optional .foreman/local.toml (where checkouts are)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import schema

TIERS = ("lint", "fast", "seam", "full")
LEDGER_DEFAULTS = {
    "tasks": "board/tasks",
    "board": "board/BOARD.md",
    "plans": "plans",
    "decisions": "decisions",
    "handoff": "handoff/LATEST.md",
    "constraints": "CONSTRAINTS.md",
    "runs": "runs",
}
OVERRIDE_FILE = ".foreman/repo.toml"
OVERRIDE_KEYS = ("tiers", "escalate", "full")
LOCAL_FILE = ".foreman/local.toml"   # this machine only (gitignored): where checkouts are
DEFAULT_REPOS_DIR = ".foreman/repos"  # where a repo with a remote and no path is checked out


class ConfigError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class Repo:
    name: str
    data: dict
    path: Path
    source: Path
    override: Path | None = None  # the repo's own .foreman/repo.toml, when it supplied keys
    override_keys: tuple[str, ...] = ()
    path_source: str = ""  # which file or default decided `path`

    @property
    def remote(self) -> str | None:
        """The URL to clone from, or None for a repo that has none or is `local_only`."""
        return None if self.data.get("local_only") else (self.data.get("remote") or None)

    @property
    def max_writers(self) -> int:
        return self.data.get("max_writers", 1)

    @property
    def default_branch(self) -> str:
        return self.data.get("default_branch", "main")

    @property
    def tiers(self) -> dict:
        return self.data.get("tiers", {})

    @property
    def escalate(self) -> list[str]:
        return self.data.get("escalate", [])

    def source_of(self, key: str) -> Path:
        return self.override if key in self.override_keys and self.override else self.source


@dataclass
class Workspace:
    root: Path
    data: dict
    shared: Path | None = None  # the workspace's main checkout: `root`, unless `root` is a linked worktree of it
    repos: dict[str, Repo] = field(default_factory=dict)
    profiles: dict[str, dict] = field(default_factory=dict)
    profile_sources: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    local: dict = field(default_factory=dict)  # this machine's .foreman/local.toml (empty when absent or invalid)

    @property
    def name(self) -> str:
        return self.data["name"]

    def ledger_path(self, key: str) -> Path:
        rel = self.data.get("ledger", {}).get(key, LEDGER_DEFAULTS[key])
        return self.root / rel

    @property
    def default_profile(self) -> str:
        return self.data.get("default_profile", "worker-default")

    @property
    def warn_total_writers(self) -> int:
        return self.data.get("warn_total_writers", 4)

    @property
    def resources(self) -> dict[str, dict]:
        return self.data.get("resources", {})

    def resolved_profile(self, name: str) -> dict:
        """The profile with its `extends` chain applied (lists concatenate, tables merge, scalars override)."""
        chain: list[str] = []
        current: str | None = name
        while current:
            if current in chain:
                raise ConfigError([f"profiles: extends cycle {' -> '.join(chain + [current])}"])
            if current not in self.profiles:
                raise ConfigError([f"profiles: unknown profile {current!r}"])
            chain.append(current)
            current = self.profiles[current].get("extends")
        merged: dict = {}
        for prof in reversed(chain):
            merged = _merge(merged, {k: v for k, v in self.profiles[prof].items() if k != "extends"})
        merged["_chain"] = chain
        return merged


def _merge(base: dict, top: dict) -> dict:
    out = dict(base)
    for key, value in top.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        elif isinstance(value, list) and isinstance(out.get(key), list):
            out[key] = out[key] + [v for v in value if v not in out[key]]
        else:
            out[key] = value
    return out


def _read_toml(path: Path, problems: list[str]) -> dict | None:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        problems.append(f"{path.name}: invalid TOML: {e}")
    except OSError as e:
        problems.append(f"{path}: {e}")
    return None


def find_root(start: Path | None = None, explicit: str | None = None) -> Path | None:
    """The workspace root: --workspace, else FOREMAN_WORKSPACE, else the nearest ancestor with workspace.toml."""
    for candidate in (explicit, os.environ.get("FOREMAN_WORKSPACE")):
        if candidate:
            p = Path(candidate).expanduser().resolve()
            return p if (p / "workspace.toml").is_file() else None
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if (d / "workspace.toml").is_file():
            return d
    return None


def shared_root(root: Path) -> Path:
    """The workspace's main checkout when `root` is a linked git worktree of it, else `root`.

    Checkouts of the coordinated repos and .foreman/local.toml belong to the machine, not to one worktree of the
    workspace, so relative repo paths and the local file are resolved from here. Read from git's own files (a
    linked worktree's `.git` is a file naming its git dir, which holds `commondir`), so no process is started.
    """
    dotgit = root / ".git"
    try:
        if not dotgit.is_file():
            return root
        text = dotgit.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir:"):
            return root
        gitdir = Path(text[len("gitdir:"):].strip())
        if not gitdir.is_absolute():
            gitdir = root / gitdir
        common = Path((gitdir / "commondir").read_text(encoding="utf-8").strip())
        if not common.is_absolute():
            common = gitdir / common
        common = common.resolve()
    except OSError:
        return root
    main = common.parent
    return main if common.name == ".git" and (main / "workspace.toml").is_file() else root


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def load(root: Path) -> Workspace:
    problems: list[str] = []
    data = _read_toml(root / "workspace.toml", problems)
    if data is None:
        raise ConfigError(problems)
    problems += [f"workspace.toml: {e}" for e in schema.validate(data, "workspace")]
    shared = shared_root(root)
    ws = Workspace(root=root, data=data, shared=shared)

    local: dict = {}
    local_path = shared / LOCAL_FILE
    if local_path.is_file():
        ld = _read_toml(local_path, problems)
        if ld is not None:
            lerrs = schema.validate(ld, "local")
            problems += [f"{LOCAL_FILE}: {e}" for e in lerrs]
            local = {} if lerrs else ld
    ws.local = local
    if local.get("repos_dir"):
        repos_dir, dir_source = _resolve(shared, local["repos_dir"]), f"repos_dir in {LOCAL_FILE}"
    elif data.get("repos_dir"):
        repos_dir, dir_source = _resolve(shared, data["repos_dir"]), "repos_dir in workspace.toml"
    else:
        repos_dir, dir_source = _resolve(shared, DEFAULT_REPOS_DIR), f"default {DEFAULT_REPOS_DIR}"

    for path in sorted((root / "profiles").glob("*.toml")):
        prof = _read_toml(path, problems)
        if prof is None:
            continue
        problems += [f"profiles/{path.name}: {e}" for e in schema.validate(prof, "profile")]
        ws.profiles[path.stem] = prof
        ws.profile_sources[path.stem] = path

    for path in sorted((root / "repos").glob("*.toml")):
        rd = _read_toml(path, problems)
        if rd is None:
            continue
        errs = schema.validate(rd, "repo")
        problems += [f"repos/{path.name}: {e}" for e in errs]
        if errs:
            continue
        local_repo = local.get("repos", {}).get(path.stem, {})
        if local_repo.get("path"):
            repo_path, path_source = _resolve(shared, local_repo["path"]), LOCAL_FILE
        elif rd.get("path"):
            repo_path, path_source = _resolve(shared, rd["path"]), f"repos/{path.name}"
        elif rd.get("remote"):
            repo_path, path_source = repos_dir / path.stem, dir_source
        else:
            problems.append(f"repos/{path.name}: needs `remote` (where to get it) or `path` (where it is)")
            continue
        repo = Repo(name=path.stem, data=rd, path=repo_path, source=path, path_source=path_source)
        override = repo_path / OVERRIDE_FILE
        if override.is_file():
            od = _read_toml(override, problems)
            if od is not None:
                oerrs = schema.validate(od, "repo-override")
                problems += [f"{override}: {e}" for e in oerrs]
                if not oerrs:
                    repo.data = {**rd, **{k: od[k] for k in OVERRIDE_KEYS if k in od}}
                    repo.override = override
                    repo.override_keys = tuple(k for k in OVERRIDE_KEYS if k in od)
        ws.repos[repo.name] = repo

    for name in local.get("repos", {}):
        if not (root / "repos" / f"{name}.toml").is_file():
            problems.append(f"{LOCAL_FILE}: repos.{name} is not a repo of this workspace (no repos/{name}.toml)")
    problems += _cross_checks(ws)
    if problems:
        raise ConfigError(problems)
    return ws


def _cross_checks(ws: Workspace) -> list[str]:
    problems: list[str] = []
    if ws.profiles and ws.default_profile not in ws.profiles:
        problems.append(f"workspace.toml: default_profile {ws.default_profile!r} is not in profiles/")
    for name, prof in ws.profiles.items():
        if prof.get("extends") and prof["extends"] not in ws.profiles:
            problems.append(f"profiles/{name}.toml: extends unknown profile {prof['extends']!r}")
    for name in ws.profiles:
        try:
            ws.resolved_profile(name)
        except ConfigError as e:
            problems += e.problems
    for repo in ws.repos.values():
        where = f"repos/{repo.name}.toml"
        if repo.data.get("profile") and repo.data["profile"] not in ws.profiles:
            problems.append(f"{where}: profile {repo.data['profile']!r} is not in profiles/")
        for use in repo.data.get("uses_resources", []):
            if use["resource"] not in ws.resources:
                problems.append(f"{where}: resource {use['resource']!r} is not declared in workspace.toml")
        if not repo.path.is_dir():
            hint = ": run `foreman sync` to clone it" if repo.remote else ""
            ws.warnings.append(f"{where}: path {repo.path} does not exist{hint}")
    from . import runners  # here, not at the top: runners reads the types above
    errors, warnings = runners.config_problems(ws, LOCAL_FILE)
    ws.warnings += warnings
    return problems + errors
