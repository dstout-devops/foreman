"""Self-hosted Actions runners: the configuration model, its cross-checks, the workflow scan behind `foreman
runners check`, and what `foreman doctor` reports about a machine that hosts them (docs/runners.md).

Nothing in this module starts, registers or stops a runner, and nothing here writes anywhere."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
ALWAYS_LABELS = ("self-hosted", "foreman")  # every runner carries these beside its environment's labels
HOSTED_LABEL = re.compile(r"^(ubuntu|windows|macos)-", re.I)  # names GitHub gives its own runners
WORKFLOW_DIR = ".github/workflows"
RUNTIMES_WITHOUT_HOST_SOCKET = ("wslc",)  # `socket` mounts Docker's own daemon; `dind` works on either runtime


@dataclass(frozen=True)
class Env:
    """A runner environment: `[runner_envs.<name>]` in workspace.toml."""
    name: str
    data: dict

    @property
    def image(self) -> str:
        return self.data["image"]

    @property
    def labels(self) -> list[str]:
        return self.data.get("labels") or [f"foreman-{self.name}"]

    @property
    def all_labels(self) -> list[str]:
        return [*ALWAYS_LABELS, *self.labels]

    @property
    def docker(self) -> str:
        return self.data.get("docker", "none")


@dataclass(frozen=True)
class Pool:
    """One entry of a repo's `[runners] pools`: this repo wants `count` runners of environment `env`."""
    repo: str
    data: dict

    @property
    def env(self) -> str:
        return self.data["env"]

    @property
    def count(self) -> int:
        return self.data.get("count", 1)

    @property
    def variable(self) -> str:
        return self.data.get("variable") or "RUNS_ON_" + self.env.upper().replace("-", "_")

    @property
    def hosted(self) -> str:
        return self.data.get("hosted", "ubuntu-latest")

    def expression(self) -> str:
        """The `runs-on` value that follows the pool's variable and falls back to the hosted label."""
        return f"${{{{ fromJSON(vars.{self.variable} || '\"{self.hosted}\"') }}}}"


@dataclass(frozen=True)
class Host:
    """`[runners]` in .foreman/local.toml: whether this machine runs pools, and how."""
    data: dict

    @property
    def enabled(self) -> bool:
        return bool(self.data.get("host", False))

    @property
    def max_running(self) -> int:
        return self.data.get("max_running", 2)

    @property
    def runtime(self) -> str:
        return self.data.get("runtime", "auto")

    def executable(self, runtime: str) -> str:
        return self.data.get(runtime, runtime)


def envs(ws) -> dict[str, Env]:
    return {name: Env(name, data) for name, data in ws.data.get("runner_envs", {}).items()}


def pools(repo) -> list[Pool]:
    return [Pool(repo.name, p) for p in repo.data.get("runners", {}).get("pools", [])]


def host(ws) -> Host:
    return Host(ws.local.get("runners", {}))


def hosted_repos(ws) -> list[str]:
    """The repos whose pools this machine runs: none unless it volunteers."""
    h = host(ws)
    if not h.enabled:
        return []
    only = h.data.get("repos")
    return sorted(n for n, r in ws.repos.items() if pools(r) and (only is None or n in only))


def config_problems(ws, local_file: str) -> tuple[list[str], list[str]]:
    """Cross-file checks schemas cannot make: (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []
    all_envs = envs(ws)
    hosted_names = {p.hosted.lower() for r in ws.repos.values() for p in pools(r)}
    seen: dict[str, str] = {}
    for name, env in sorted(all_envs.items()):
        where = f"workspace.toml: runner_envs.{name}"
        if not NAME.match(name):
            errors.append(f"{where}: the name must match {NAME.pattern}")
        for label in env.labels:
            low = label.lower()
            if low in ALWAYS_LABELS:
                errors.append(f"{where}: label {label!r} is on every runner already; give the environment its own")
            elif HOSTED_LABEL.match(low) or low in hosted_names:
                errors.append(f"{where}: label {label!r} is a hosted runner's name")
            elif low in seen and seen[low] != name:
                errors.append(f"{where}: label {label!r} is also runner_envs.{seen[low]}'s; a label selects one "
                              "environment")
            seen.setdefault(low, name)
        if env.docker == "socket" and not env.data.get("allow_host_docker"):
            errors.append(f'{where}: docker = "socket" hands a job the host\'s Docker; it needs '
                          "allow_host_docker = true")
        if "cpus" in env.data and env.data["cpus"] <= 0:
            errors.append(f"{where}: cpus must be above 0")
        for path in env.data.get("caches", []):
            if not path.startswith("/") or path == "/":
                errors.append(f"{where}: cache {path!r} must be an absolute path inside the container")
        build = env.data.get("build")
        if build and not (ws.root / build / "Dockerfile").is_file():
            errors.append(f"{where}: build = {build!r} has no Dockerfile")

    for repo in ws.repos.values():
        if "runners" not in repo.data:
            continue
        where = f"repos/{repo.name}.toml: runners"
        if not repo.remote:
            errors.append(f"{where}: a repo with no remote (or local_only) has no Actions to run")
        mine = pools(repo)
        if not mine:
            errors.append(f"{where}: pools is empty; remove [runners] or name a pool")
        used: set[str] = set()
        variables: dict[str, str] = {}
        for pool in mine:
            if pool.env not in all_envs:
                errors.append(f"{where}: pool env {pool.env!r} is not a [runner_envs] table in workspace.toml")
            if pool.env in used:
                errors.append(f"{where}: two pools name env {pool.env!r}; one pool per environment")
            used.add(pool.env)
            if pool.variable in variables:
                errors.append(f"{where}: pools {variables[pool.variable]!r} and {pool.env!r} share the variable "
                              f"{pool.variable}")
            variables.setdefault(pool.variable, pool.env)

    for name in host(ws).data.get("repos", []):
        if name not in ws.repos:
            errors.append(f"{local_file}: runners.repos names {name!r}, which is not a repo of this workspace")
        elif not pools(ws.repos[name]):
            warnings.append(f"{local_file}: runners.repos names {name!r}, which has no pools")
    return errors, warnings


# --- the workflow scan -------------------------------------------------------------------------------------------

@dataclass
class Job:
    repo: str
    file: str   # repo-relative, forward slashes
    line: int
    job: str
    value: str  # the runs-on value as written (labels joined when it was a list)
    kind: str   # pool | hosted | unmatched | unreadable
    note: str
    suggest: str = ""

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    def __str__(self) -> str:
        text = f"[{self.kind:10}] {self.repo} {self.file}:{self.line} {self.job}: runs-on {self.value}: {self.note}"
        return text + (f"\n             use: runs-on: {self.suggest}" if self.suggest else "")


_KEY = re.compile(r"^(\s*)([A-Za-z_][\w-]*)\s*:\s*(.*)$")


def _uncomment(value: str) -> str:
    """Drop a trailing YAML comment: a `#` after whitespace, outside quotes."""
    quote = ""
    for i, ch in enumerate(value):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or value[i - 1].isspace()):
            return value[:i].rstrip()
    return value.rstrip()


def _unquote(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'" else value


def _labels(value: str, following: list[str], indent: int) -> tuple[list[str] | None, str]:
    """(labels, written form) for a runs-on value; labels is None when a line scan cannot be sure of them."""
    if "${{" in value:
        return None, value
    if value == "":
        items: list[str] = []
        for line in following:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            depth = len(line) - len(line.lstrip())
            body = line.strip()
            if depth < indent or (depth == indent and not body.startswith("- ")):
                break
            if not body.startswith("- "):
                return None, "(a mapping)"
            item = _unquote(_uncomment(body[2:]))
            if "${{" in item or not item:
                return None, "(a list with an expression)"
            items.append(item)
        return (items, "[" + ", ".join(items) + "]") if items else (None, "(empty)")
    if value.startswith("["):
        if not value.endswith("]"):
            return None, value
        items = [_unquote(v) for v in value[1:-1].split(",") if v.strip()]
        return (items, value) if items else (None, value)
    if value[0] in "{|>&*!":
        return None, value
    return [_unquote(value)], value


def scan(text: str) -> list[tuple[int, str, str, int, list[str]]]:
    """Every `runs-on` under `jobs:` in one workflow file: (line number, job id, value, the key's indent, the
    lines after it).

    A line scan, not a YAML parser (the core has none): it finds the lines and leaves judging them to `_labels`,
    which says so when it cannot be sure."""
    lines = text.splitlines()
    found: list[tuple[int, str, str, int, list[str]]] = []
    in_jobs, job_indent, job = False, None, "?"
    for i, raw in enumerate(lines):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _KEY.match(raw)
        indent = len(raw) - len(raw.lstrip())
        if indent == 0:
            in_jobs = bool(m) and m.group(2) == "jobs"
            job_indent = None
            continue
        if not in_jobs or not m:
            continue
        if job_indent is None:
            job_indent = indent
        if indent == job_indent:
            job = m.group(2)
        elif m.group(2) == "runs-on" and indent > job_indent:
            found.append((i + 1, job, _uncomment(m.group(3)), indent, lines[i + 1:]))
    return found


def _classify(repo_name: str, file: str, line: int, job: str, value: str, indent: int, following: list[str],
              mine: list[Pool], all_envs: dict[str, Env]) -> Job:
    def made(kind: str, shown: str, note: str, suggest: str = "") -> Job:
        return Job(repo_name, file, line, job, shown, kind, note, suggest)

    labels, shown = _labels(value, following, indent)
    if labels is None:
        for pool in mine:
            if re.search(rf"\bvars\.{re.escape(pool.variable)}\b", value):
                return made("pool", shown, f"follows the variable {pool.variable} (pool {pool.env})")
        why = "a matrix value" if "matrix." in value else "not something a line scan can read"
        return made("unreadable", shown, f"{why}; check it by hand")
    low = {x.lower() for x in labels}
    for pool in mine:
        env = all_envs.get(pool.env)
        if env and low <= {x.lower() for x in env.all_labels}:
            return made("pool", shown, f"pool {pool.env}, always: it never runs hosted", pool.expression())
    if len(labels) == 1 and "self-hosted" not in low:
        for pool in mine:
            if pool.hosted.lower() in low:
                return made("hosted", shown, f"hosted; pool {pool.env} can take it", pool.expression())
        if HOSTED_LABEL.match(labels[0]):
            others = ", ".join(sorted({p.hosted for p in mine}))
            return made("hosted", shown, f"hosted; no pool's `hosted` is this label (pools have: {others})")
    return made("unmatched", shown, "no environment of this repo carries these labels: the job would wait for ever")


def check_repo(ws, repo) -> tuple[list[Job], list[str]]:
    """(jobs, notes) for one repo's checkout as it stands on disk."""
    mine = pools(repo)
    if not mine:
        return [], [f"{repo.name}: no pools (no [runners] in repos/{repo.name}.toml)"]
    folder = repo.path / WORKFLOW_DIR
    if not repo.path.is_dir():
        return [], [f"{repo.name}: {repo.path} does not exist"]
    files = sorted(p for p in folder.glob("*") if p.suffix in (".yml", ".yaml")) if folder.is_dir() else []
    if not files:
        return [], [f"{repo.name}: no workflows in {WORKFLOW_DIR}; nothing asks for a runner"]
    all_envs = envs(ws)
    jobs: list[Job] = []
    notes: list[str] = []
    for path in files:
        rel = f"{WORKFLOW_DIR}/{path.name}"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            notes.append(f"{repo.name}: {rel}: {e}")
            continue
        for line, job, value, indent, following in scan(text):
            jobs.append(_classify(repo.name, rel, line, job, value, indent, following, mine, all_envs))
    return jobs, notes


def check(ws, names: list[str] | None = None) -> tuple[list[Job], list[str]]:
    unknown = [n for n in (names or []) if n not in ws.repos]
    if unknown:
        raise ValueError(f"unknown repo: {', '.join(unknown)}")
    jobs: list[Job] = []
    notes: list[str] = []
    for name in names or sorted(n for n, r in ws.repos.items() if pools(r)):
        j, n = check_repo(ws, ws.repos[name])
        jobs += j
        notes += n
    if not names and not jobs and not notes:
        notes.append("no repo has pools: add [runners] to a repos/<name>.toml")
    return jobs, notes


def lint_warnings(ws) -> list[tuple[str, str]]:
    """(where, message) for jobs in repos this machine hosts that would never reach a runner, or cannot be read."""
    out: list[tuple[str, str]] = []
    for name in hosted_repos(ws):
        jobs, _ = check_repo(ws, ws.repos[name])
        for j in jobs:
            if j.kind in ("unmatched", "unreadable"):
                out.append((f"repos/{name}.toml", f"{j.file}:{j.line} job {j.job}: runs-on {j.value}: {j.note} "
                            f"(`foreman runners check {name}`)"))
    return out


# --- doctor ------------------------------------------------------------------------------------------------------

_FORGE_SLUG = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I)


def slug(remote: str | None) -> str | None:
    """`owner/name` when the remote is on the forge whose Actions these runners serve."""
    m = _FORGE_SLUG.search(remote or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def resolve_runtime(ws, run, which) -> tuple[str | None, str]:
    """(runtime, why) for this machine: what `runtime = "auto"` picks, or whether the named one works."""
    h = host(ws)
    all_envs = envs(ws)
    need_docker = sorted({p.env for n in hosted_repos(ws) for p in pools(ws.repos[n])
                          if p.env in all_envs and all_envs[p.env].docker == "socket"})

    def usable(runtime: str) -> tuple[bool, str]:
        exe = h.executable(runtime)
        if which(exe) is None:
            return False, f"{exe} is not on PATH"
        if runtime in RUNTIMES_WITHOUT_HOST_SOCKET:
            if need_docker:
                return False, f"{runtime} has no host Docker socket to give (environment {', '.join(need_docker)})"
            code, out = run(exe, "version")
            return code == 0, "answers" if code == 0 else f"`{exe} version` failed: {out.splitlines()[-1] if out else '?'}"
        code, out = run(exe, "version", "--format", "{{.Server.Os}}")
        if code != 0:
            return False, f"the {runtime} daemon does not answer"
        return out.strip().lower() == "linux", ("runs Linux containers" if out.strip().lower() == "linux"
                                                else f"runs {out.strip()} containers, not Linux")

    order = ("wslc", "docker") if h.runtime == "auto" else (h.runtime,)
    reasons = []
    for runtime in order:
        ok, why = usable(runtime)
        if ok:
            prefix = "; ".join(reasons)
            return runtime, (f"{prefix}; so {runtime}: {why}" if prefix else f"{runtime} {why}")
        reasons.append(why)
    return None, "; ".join(reasons)


def doctor(ws, run, which) -> list[tuple[str, str, str]]:
    """(status, name, detail) lines. Reads only: nothing is started, registered or changed."""
    if not ws.data.get("runner_envs") and not any(pools(r) for r in ws.repos.values()):
        return []
    h = host(ws)
    if not h.enabled:
        return [("ok", "runners", "this machine hosts no runners (no `host = true` under [runners] in "
                 ".foreman/local.toml)")]
    names = hosted_repos(ws)
    if not names:
        return [("warn", "runners", "this machine hosts, but no repo it may host has pools")]
    out: list[tuple[str, str, str]] = []
    runtime, why = resolve_runtime(ws, run, which)
    asked = "" if h.runtime == "auto" else f" (runtime = {h.runtime!r})"
    out.append(("ok" if runtime else "fail", "runners runtime", (why if runtime else f"none usable: {why}") + asked))
    wanted = sum(p.count for n in names for p in pools(ws.repos[n]))
    status = "ok" if wanted <= h.max_running else "warn"
    short = "" if status == "ok" else ": some pools will be short"
    out.append((status, "runners capacity", f"pools want {wanted}, max_running is {h.max_running}{short}"))
    for name in names:
        repo = ws.repos[name]
        label = f"runners {name}"
        s = slug(repo.remote)
        if s is None:
            out.append(("fail", label, f"remote {repo.remote!r} is not a repository whose Actions `gh` can reach"))
            continue
        if which("gh") is None:
            out.append(("warn", label, "gh is not on PATH: cannot check visibility or admin rights"))
            continue
        code, text = run("gh", "api", f"repos/{s}", "--jq", "[.visibility, (.permissions.admin | tostring)] | join(\" \")")
        parts = text.split()
        if code != 0 or len(parts) != 2:
            out.append(("warn", label, f"could not read {s} with gh: {text.splitlines()[-1] if text else '?'}"))
            continue
        visibility, admin = parts
        if admin != "true":
            out.append(("fail", label, f"{s}: gh's login has no admin right, which registering a runner needs"))
        elif visibility == "public" and not repo.data["runners"].get("allow_public"):
            out.append(("fail", label, f"{s} is public: runners are refused without allow_public = true "
                        "(docs/runners.md, Security)"))
        else:
            note = " (public, allowed by allow_public)" if visibility == "public" else ""
            wants = ", ".join(f"{p.count} x {p.env}" for p in pools(repo))
            out.append(("ok", label, f"{s} is {visibility}{note}; admin; wants {wants}"))
    return out
