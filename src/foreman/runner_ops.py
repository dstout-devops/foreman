"""Self-hosted Actions runners: the commands that act (docs/runners.md, section 3).

`build`, `up`, `down`, `status` and `prune`, over a container runtime (`wslc` or `docker`: one command set serves
both) and the forge's API through `gh`. Nothing is recorded in the ledger: what should exist comes from the
configuration, what does exist from the runtime's containers and the repo's registered runners, and every command
acts on the difference. The one thing kept on disk is that a repo was taken `down`, a file under .foreman/run/.

Every process is started through `ex(cmd, env=None) -> (exit code, output)`, so tests replace it. A just-in-time
configuration is a credential: it goes from `gh`'s output to the container's environment through the child
process's environment, and is never printed, logged, written, or put on a command line."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import runners

JIT_ENV = "RUNNER_JITCONFIG"  # the name the runner's command reads the configuration from
DEFAULT_COMMAND = ["/bin/sh", "-c", f'exec ./run.sh --jitconfig "${JIT_ENV}"']
HOST_DOCKER_SOCKET = "/var/run/docker.sock"
NAME_MAX = 64  # the forge's limit on a runner's name


class RunnerError(Exception):
    pass


def execute(cmd: list[str], env: dict[str, str] | None = None, timeout: int = 120) -> tuple[int, str]:
    """Run one command; `env` is added to the child's environment only."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env={**os.environ, **env} if env else None)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return out.returncode, ((out.stdout or "") + (out.stderr or "")).replace("\x00", "").strip()


def _last(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1].strip() if lines else "?"


def machine_tag() -> str:
    """Four characters that tell this machine's runners from another host's in the same repo."""
    return hashlib.sha1(platform.node().lower().encode("utf-8")).hexdigest()[:4]


def prefix(ws) -> str:
    return ws.data.get("runners", {}).get("name_prefix") or f"fm-{ws.name}"


# --- the container runtime ---------------------------------------------------------------------------------------

@dataclass
class Container:
    name: str
    repo: str
    env: str
    running: bool
    created: str = ""


class Runtime:
    """`wslc` and `docker` take the same commands for everything used here; only the executable differs."""

    def __init__(self, name: str, exe: str, ex=execute):
        self.name, self.exe, self.ex = name, exe, ex

    def image_created(self, image: str) -> datetime | None:
        code, out = self.ex([self.exe, "image", "inspect", image])
        if code != 0:
            return None
        try:
            data = json.loads(out[out.index("["):])
            stamp = data[0]["Created"]
            return datetime.fromisoformat(re.sub(r"(\.\d{6})\d*", r"\1", stamp).replace("Z", "+00:00"))
        except (ValueError, LookupError, TypeError):
            return datetime.fromtimestamp(0, timezone.utc)  # there, of unknown age

    def containers(self, workspace: str) -> list[Container]:
        code, out = self.ex([self.exe, "ps", "-a", "--filter", f"label=foreman.workspace={workspace}",
                             "--format", "json"])
        if code != 0:
            raise RunnerError(f"{self.name}: cannot list containers: {_last(out)}")
        found: list[Container] = []
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            labels = row.get("Labels") or ""
            repo = re.search(r"(?:^|,)foreman\.repo=([^,]+)", labels)
            env = re.search(r"(?:^|,)foreman\.env=([^,]+)", labels)
            if repo and env:
                found.append(Container(row.get("Names", ""), repo.group(1), env.group(1),
                                       row.get("State") == "running", row.get("CreatedAt", "")))
        return found

    def start(self, name: str, image: str, labels: dict[str, str], env: dict[str, str], secret: dict[str, str],
              volumes: dict[str, str], command: list[str], cpus=None, memory: str | None = None,
              docker: str = "none") -> tuple[bool, str]:
        cmd = [self.exe, "run", "-d", "--rm", "--pull", "never", "--name", name]
        for k, v in labels.items():
            cmd += ["--label", f"{k}={v}"]
        for k, v in env.items():
            cmd += ["-e", f"{k}={v}"]
        for k in secret:
            cmd += ["-e", k]  # the name only: the value is taken from this process's environment
        for vol, path in volumes.items():
            cmd += ["-v", f"{vol}:{path}"]
        if cpus is not None:
            cmd += ["--cpus", str(cpus)]
        if memory:
            cmd += ["--memory", memory]
        if docker == "dind":   # a daemon of the runner's own: the image starts it; this lets it
            cmd += ["--privileged"] if self.name == "docker" else ["--cap-add", "ALL"]
        elif docker == "socket":
            cmd += ["-v", f"{HOST_DOCKER_SOCKET}:{HOST_DOCKER_SOCKET}"]
        code, out = self.ex([*cmd, image, *command], env=secret)
        return code == 0, _last(out)

    def stop(self, name: str) -> bool:
        return self.ex([self.exe, "stop", name])[0] == 0

    def remove(self, name: str) -> bool:
        return self.ex([self.exe, "rm", "-f", name])[0] == 0

    def volumes(self, starting: str) -> list[str]:
        code, out = self.ex([self.exe, "volume", "list", "--format", "json"])
        names = []
        for line in out.splitlines() if code == 0 else []:
            try:
                names.append(json.loads(line).get("Name", ""))
            except ValueError:
                continue
        return sorted(n for n in names if n.startswith(starting))

    def remove_volume(self, name: str) -> bool:
        return self.ex([self.exe, "volume", "remove", name])[0] == 0


def runtime_for(ws, ex=execute, which=None) -> Runtime:
    import shutil
    which = which or shutil.which
    name, why = runners.resolve_runtime(ws, lambda *cmd: ex(list(cmd)), which)
    if name is None:
        raise RunnerError(f"no container runtime is usable: {why}")
    return Runtime(name, runners.host(ws).executable(name), ex)


# --- the forge ---------------------------------------------------------------------------------------------------

@dataclass
class Registration:
    id: int
    name: str
    online: bool
    busy: bool


def gh_access(ex, slug: str) -> tuple[str, bool] | str:
    """(visibility, admin), or a sentence saying why it could not be read."""
    code, out = ex(["gh", "api", f"repos/{slug}", "--jq",
                    '[.visibility, (.permissions.admin | tostring)] | join(" ")'])
    parts = out.split()
    if code != 0 or len(parts) != 2:
        return f"could not read {slug} with gh: {_last(out)}"
    return parts[0], parts[1] == "true"


def gh_runners(ex, slug: str) -> list[Registration]:
    code, out = ex(["gh", "api", f"repos/{slug}/actions/runners", "--paginate", "--jq",
                    '.runners[] | [(.id | tostring), .name, .status, (.busy | tostring)] | join(" ")'])
    if code != 0:
        raise RunnerError(f"{slug}: cannot list runners: {_last(out)}")
    regs = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0].isdigit():
            regs.append(Registration(int(parts[0]), parts[1], parts[2] == "online", parts[3] == "true"))
    return regs


def gh_jit(ex, slug: str, name: str, labels: list[str]) -> tuple[str | None, str]:
    """(configuration, error). The configuration is a credential: callers pass it on and never show it."""
    cmd = ["gh", "api", "-X", "POST", f"repos/{slug}/actions/runners/generate-jitconfig",
           "-f", f"name={name}", "-F", "runner_group_id=1", "-f", "work_folder=_work"]
    for label in labels:
        cmd += ["-f", f"labels[]={label}"]
    code, out = ex([*cmd, "--jq", ".encoded_jit_config"])
    if code != 0 or not out or " " in out.strip() or len(out.strip()) < 40:
        return None, _last(out) if code != 0 else "gh returned no configuration"
    return out.strip(), ""


def gh_delete(ex, slug: str, runner_id: int) -> bool:
    """False when the forge refuses, which it does for a runner that has a job."""
    return ex(["gh", "api", "-X", "DELETE", f"repos/{slug}/actions/runners/{runner_id}"])[0] == 0


# --- what exists -------------------------------------------------------------------------------------------------

@dataclass
class RepoState:
    repo: str
    slug: str = ""
    refused: str = ""           # why this repo gets no runners; empty when it may
    paused: bool = False
    containers: list[Container] = field(default_factory=list)
    registrations: list[Registration] = field(default_factory=list)

    def reg(self, name: str) -> Registration | None:
        return next((r for r in self.registrations if r.name == name), None)

    def kind(self, c: Container) -> str:
        """idle | busy | starting (not yet online) | orphan (no registration: finished or dead) | exited"""
        if not c.running:
            return "exited"
        r = self.reg(c.name)
        if r is None:
            return "orphan"
        return "busy" if r.busy else "idle" if r.online else "starting"

    def of(self, env: str, *kinds: str) -> list[Container]:
        return [c for c in self.containers if c.env == env and self.kind(c) in kinds]

    def stale(self, mine) -> list[Registration]:
        """Registrations of this machine's that are offline and have no container here."""
        here = {c.name for c in self.containers}
        return [r for r in self.registrations if mine(r.name) and not r.online and r.name not in here]


def _pause_file(ws, repo: str) -> Path:
    return (ws.shared or ws.root) / ".foreman" / "run" / "runners" / f"{repo}.down"


def _mine(ws):
    start, tag = prefix(ws) + "-", f"-{machine_tag()}-"
    return lambda name: name.startswith(start) and tag in name


def _require_host(ws) -> None:
    if not runners.host(ws).enabled:
        raise RunnerError("this machine hosts no runners: set `host = true` under [runners] in .foreman/local.toml")


def _targets(ws, names: list[str] | None) -> list[str]:
    unknown = [n for n in (names or []) if n not in ws.repos]
    if unknown:
        raise RunnerError(f"unknown repo: {', '.join(unknown)}")
    hosted = runners.hosted_repos(ws)
    not_hosted = [n for n in (names or []) if n not in hosted]
    if not_hosted:
        raise RunnerError(f"not hosted by this machine (no pools, or left out of runners.repos): "
                          f"{', '.join(not_hosted)}")
    return list(names) if names else hosted


def snapshot(ws, rt: Runtime, ex, names: list[str]) -> dict[str, RepoState]:
    containers = rt.containers(ws.name)
    states: dict[str, RepoState] = {}
    for name in names:
        repo = ws.repos[name]
        st = RepoState(name, paused=_pause_file(ws, name).is_file(),
                       containers=[c for c in containers if c.repo == name])
        states[name] = st
        st.slug = runners.slug(repo.remote) or ""
        if not st.slug:
            st.refused = f"remote {repo.remote!r} is not a repository whose Actions `gh` can reach"
            continue
        access = gh_access(ex, st.slug)
        if isinstance(access, str):
            st.refused = access
        elif not access[1]:
            st.refused = f"gh's login has no admin right on {st.slug}"
        elif access[0] == "public" and not repo.data.get("runners", {}).get("allow_public"):
            st.refused = f"{st.slug} is public and its file does not say allow_public = true"
        if not st.refused:
            st.registrations = gh_runners(ex, st.slug)
    return states


def _volume(ws, repo: str, env: str, path: str) -> str:
    return f"{prefix(ws)}-{repo}-{env}-{hashlib.sha1(path.encode('utf-8')).hexdigest()[:8]}"


# --- the commands ------------------------------------------------------------------------------------------------

def build(ws, rt: Runtime, names: list[str] | None, stream=subprocess.call) -> list[tuple[str, int]]:
    """Build (`build` set) or pull each environment's image; output goes straight to the terminal."""
    all_envs = runners.envs(ws)
    unknown = [n for n in (names or []) if n not in all_envs]
    if unknown:
        raise RunnerError(f"unknown environment: {', '.join(unknown)}")
    wanted = names or sorted({p.env for n in runners.hosted_repos(ws) for p in runners.pools(ws.repos[n])})
    results = []
    for name in wanted:
        env = all_envs[name]
        folder = env.data.get("build")
        cmd = [rt.exe, "build", "-t", env.image, str(ws.root / folder)] if folder else [rt.exe, "pull", env.image]
        results.append((name, stream(cmd)))
    return results


def up(ws, rt: Runtime, ex=execute, names: list[str] | None = None, dry_run: bool = False) -> tuple[list[str], bool]:
    """One reconcile pass: (one line per change or refusal, whether nothing went wrong)."""
    _require_host(ws)
    targets = _targets(ws, names)
    for name in names or []:      # asking for a repo by name ends its `down`
        if not dry_run:
            _pause_file(ws, name).unlink(missing_ok=True)
    states = snapshot(ws, rt, ex, targets)
    all_envs = runners.envs(ws)
    mine = _mine(ws)
    lines: list[str] = []
    ok = True
    did = "would " if dry_run else ""

    active = []
    for name in targets:
        st = states[name]
        if st.paused and name not in (names or []):
            continue
        if st.refused:
            lines.append(f"{name}: refused: {st.refused}")
            ok = False
            continue
        active.append(name)
        for c in [c for c in st.containers if not c.running]:
            lines.append(f"{name}: {did}remove exited container {c.name}")
            if not dry_run:
                rt.remove(c.name)
        for r in st.stale(mine):
            lines.append(f"{name}: {did}remove offline registration {r.name}")
            if not dry_run:
                gh_delete(ex, st.slug, r.id)

    # fill: one runner at a time across pools, so every pool gets its first before any gets its second
    running = sum(1 for c in rt.containers(ws.name) if c.running) if active else 0
    cap = runners.host(ws).max_running
    have = {(n, p.env): len(states[n].of(p.env, "idle", "busy", "starting"))
            for n in active for p in runners.pools(ws.repos[n])}
    images: dict[str, bool] = {}
    progress = True
    while progress:
        progress = False
        for name in active:
            for pool in runners.pools(ws.repos[name]):
                key = (name, pool.env)
                if have[key] >= pool.count:
                    continue
                if running >= cap:
                    continue
                env = all_envs[pool.env]
                if env.image not in images:
                    images[env.image] = rt.image_created(env.image) is not None
                    if not images[env.image]:
                        lines.append(f"{name}: image {env.image} is not here: run `foreman runners build {env.name}`")
                        ok = False
                if not images[env.image]:
                    continue
                started, note = (True, "") if dry_run else _start(ws, rt, ex, states[name], pool, env)
                if started:
                    lines.append(f"{name}: {did}start a {pool.env} runner{note}")
                    have[key] += 1
                    running += 1
                    progress = True
                else:
                    lines.append(f"{name}: could not start a {pool.env} runner: {note}")
                    ok = False
                    have[key] = pool.count  # do not retry in this pass
    for name in active:
        for pool in runners.pools(ws.repos[name]):
            if have[(name, pool.env)] < pool.count and all_envs[pool.env].image in images \
                    and images[all_envs[pool.env].image] and running >= cap:
                lines.append(f"{name}: pool {pool.env} is short ({have[(name, pool.env)]} of {pool.count}): "
                             f"max_running is {cap}")

    # excess: idle runners above `count` (a lowered count, a removed pool), newest first
    for name in active:
        st = states[name]
        counts = {p.env: p.count for p in runners.pools(ws.repos[name])}
        for env_name in sorted({c.env for c in st.containers}):
            alive = st.of(env_name, "idle", "busy", "starting")
            over = len(alive) - counts.get(env_name, 0)
            idle = sorted(st.of(env_name, "idle", "starting"), key=lambda c: c.created, reverse=True)
            for c in idle[:max(over, 0)]:
                lines.append(f"{name}: {did}stop idle {env_name} runner {c.name} (above count)")
                if not dry_run:
                    _retire(rt, ex, st, c)
    return lines, ok


def _start(ws, rt: Runtime, ex, st: RepoState, pool, env) -> tuple[bool, str]:
    name = f"{prefix(ws)}-{env.name}-{machine_tag()}-{secrets.token_hex(4)}"
    if len(name) > NAME_MAX:
        return False, f"the runner name {name!r} is over {NAME_MAX} characters: shorten runners.name_prefix"
    config, err = gh_jit(ex, st.slug, name, env.all_labels)
    if config is None:
        return False, f"no just-in-time configuration: {err}"
    labels = {"foreman.workspace": ws.name, "foreman.repo": st.repo, "foreman.env": env.name}
    volumes = {_volume(ws, st.repo, env.name, path): path for path in env.data.get("caches", [])}
    started, out = rt.start(name, env.image, labels, env.data.get("env", {}), {JIT_ENV: config}, volumes,
                            env.data.get("command") or DEFAULT_COMMAND, env.data.get("cpus"),
                            env.data.get("memory"), env.docker)
    if not started:
        for r in gh_runners(ex, st.slug):   # the registration was made with the configuration: take it back
            if r.name == name:
                gh_delete(ex, st.slug, r.id)
        return False, out
    return True, f" ({name})"


def _retire(rt: Runtime, ex, st: RepoState, c: Container) -> bool:
    """Take an idle runner away: the registration first, so a job that reached it meanwhile keeps its runner."""
    r = st.reg(c.name)
    if r is not None and not gh_delete(ex, st.slug, r.id):
        return False
    rt.stop(c.name)
    return True


def down(ws, rt: Runtime, ex=execute, names: list[str] | None = None, now: bool = False,
         volumes: bool = False) -> list[str]:
    _require_host(ws)
    targets = _targets(ws, names)
    states = snapshot(ws, rt, ex, targets)
    mine = _mine(ws)
    lines: list[str] = []
    for name in targets:
        st = states[name]
        pause = _pause_file(ws, name)
        pause.parent.mkdir(parents=True, exist_ok=True)
        pause.write_text("down: `foreman runners up " + name + "` starts this repo's runners again\n",
                         encoding="utf-8")
        left = 0
        for c in st.containers:
            kind = st.kind(c)
            if kind == "exited":
                rt.remove(c.name)
            elif kind == "busy" and not now:
                lines.append(f"{name}: left {c.name} to finish its job (`--now` stops it and fails the job)")
                left += 1
            elif kind == "busy" or kind == "orphan" or st.refused:
                rt.stop(c.name)
                lines.append(f"{name}: stopped {c.name}" + (" with its job" if kind == "busy" else ""))
            elif _retire(rt, ex, st, c):
                lines.append(f"{name}: stopped {c.name}")
            else:
                lines.append(f"{name}: left {c.name}: it took a job meanwhile")
                left += 1
        for r in st.stale(mine):
            if gh_delete(ex, st.slug, r.id):
                lines.append(f"{name}: removed offline registration {r.name}")
        if volumes:
            if left:
                lines.append(f"{name}: caches kept while a runner is still working")
            else:
                for vol in rt.volumes(f"{prefix(ws)}-{name}-"):
                    done = rt.remove_volume(vol)
                    lines.append(f"{name}: {'removed' if done else 'could not remove'} cache volume {vol}")
        lines.append(f"{name}: down" + (f", {left} still working" if left else ""))
    return lines


def prune(ws, rt: Runtime, ex=execute, names: list[str] | None = None, dry_run: bool = False) -> list[str]:
    _require_host(ws)
    states = snapshot(ws, rt, ex, _targets(ws, names))
    mine = _mine(ws)
    did = "would remove" if dry_run else "removed"
    lines: list[str] = []
    for name, st in states.items():
        if st.refused:
            lines.append(f"{name}: skipped: {st.refused}")
            continue
        for r in st.stale(mine):
            if dry_run or gh_delete(ex, st.slug, r.id):
                lines.append(f"{name}: {did} offline registration {r.name}")
        for c in st.containers:
            if st.kind(c) in ("orphan", "exited"):
                if not dry_run:
                    rt.remove(c.name)
                lines.append(f"{name}: {did} container {c.name} (no registration)")
    return lines


def status(ws, rt: Runtime, ex=execute, names: list[str] | None = None) -> dict:
    _require_host(ws)
    targets = _targets(ws, names)
    states = snapshot(ws, rt, ex, targets)
    mine = _mine(ws)
    all_envs = runners.envs(ws)
    cap = runners.host(ws).max_running
    running = sum(1 for c in rt.containers(ws.name) if c.running)
    pools_out = []
    for name in targets:
        st = states[name]
        current = None if st.refused else variables(ex, st.slug)
        for pool in runners.pools(ws.repos[name]):
            alive = st.of(pool.env, "idle", "busy", "starting")
            short = max(pool.count - len(alive), 0)
            image = all_envs[pool.env].image
            why = ""
            if st.refused:
                why = f"refused: {st.refused}"
            elif st.paused:
                why = f"down (`foreman runners up {name}`)"
            elif short and rt.image_created(image) is None:
                why = f"image {image} is not here (`foreman runners build {pool.env}`)"
            elif short and running >= cap:
                why = f"max_running is {cap}"
            elif short:
                why = "`foreman runners up` starts them"
            to = "unknown" if current is None else routed(current.get(pool.variable), all_envs[pool.env])
            if to == "local" and not alive:
                why = (why + "; " if why else "") + f"{pool.variable} sends jobs here and no runner is up: they wait"
            pools_out.append({"repo": name, "env": pool.env, "wanted": pool.count,
                              "idle": len(st.of(pool.env, "idle")), "busy": len(st.of(pool.env, "busy")),
                              "starting": len(st.of(pool.env, "starting")), "short": short, "routed": to,
                              "why": why})
    return {
        "runtime": rt.name, "running": running, "max_running": cap, "pools": pools_out,
        "stale_registrations": [f"{n}: {r.name}" for n, st in states.items() for r in st.stale(mine)],
        "orphan_containers": [f"{n}: {c.name}" for n, st in states.items() for c in st.containers
                              if st.kind(c) in ("orphan", "exited")],
    }


def status_lines(s: dict) -> list[str]:
    lines = [f"runtime {s['runtime']}: {s['running']} running, max_running {s['max_running']}"]
    for p in s["pools"]:
        parts = [f"{p['idle']} idle", f"{p['busy']} busy"] + ([f"{p['starting']} starting"] if p["starting"] else [])
        tail = f"; short {p['short']}" if p["short"] else ""
        tail += f"; jobs routed {p['routed']}"
        lines.append(f"{p['repo']} {p['env']}: wanted {p['wanted']}: {', '.join(parts)}{tail}"
                     + (f": {p['why']}" if p["why"] else ""))
    for label, key in (("offline registration with no container here", "stale_registrations"),
                       ("container with no registration", "orphan_containers")):
        lines += [f"{label}: {item} (`foreman runners prune`)" for item in s[key]]
    return lines


def image_checks(ws, rt: Runtime, now: datetime | None = None) -> list[tuple[str, str, str]]:
    """(status, name, detail) for `foreman doctor`: each hosted environment's image, and its age."""
    now = now or datetime.now(timezone.utc)
    limit = ws.data.get("runners", {}).get("image_max_age_d", 30)
    all_envs = runners.envs(ws)
    out = []
    for name in sorted({p.env for n in runners.hosted_repos(ws) for p in runners.pools(ws.repos[n])}):
        image = all_envs[name].image
        created = rt.image_created(image)
        label = f"runners image {name}"
        if created is None:
            out.append(("fail", label, f"{image} is not in {rt.name}: run `foreman runners build {name}`"))
            continue
        days = (now - created).days
        if created.timestamp() == 0:
            out.append(("warn", label, f"{image} is there; its age could not be read"))
        elif days > limit:
            out.append(("warn", label, f"{image} is {days} days old (image_max_age_d {limit}): the forge refuses "
                        f"runners that are too old; run `foreman runners build {name}`"))
        else:
            out.append(("ok", label, f"{image}, {days} days old"))
    return out


# --- keeping pools filled ----------------------------------------------------------------------------------------

def pass_lines(ws, ex=execute, runtime=runtime_for) -> list[str]:
    """One `up` pass as lines for a watch loop; a machine that hosts nothing says nothing, an error is a line."""
    if not runners.hosted_repos(ws):
        return []
    try:
        lines, _ = up(ws, runtime(ws, ex), ex)
    except RunnerError as e:
        return [f"runners: {e}"]
    return [f"runners: {line}" for line in lines]


def watch(ws_loader, interval: int, stop_file: Path, echo=print, sleep=time.sleep, one_pass=pass_lines) -> None:
    """`up` every `interval` seconds until `stop_file` appears (or Ctrl-C). A runner ends after its one job; this
    is what starts the next. Lines that only repeat the pass before (a refusal, a missing image) are said once."""
    last: list[str] = []
    while not stop_file.exists():
        lines = one_pass(ws_loader())
        if lines != last:
            stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
            for line in lines:
                echo(f"{stamp} {line}")
        last = lines
        sleep(interval)
    stop_file.unlink(missing_ok=True)


# --- routing: the repository variable a workflow's runs-on follows -----------------------------------------------

def _pool(ws, repo_name: str, env: str | None):
    if repo_name not in ws.repos:
        raise RunnerError(f"unknown repo: {repo_name}")
    mine = runners.pools(ws.repos[repo_name])
    if not mine:
        raise RunnerError(f"{repo_name} has no pools (no [runners] in repos/{repo_name}.toml)")
    if env:
        found = [p for p in mine if p.env == env]
        if not found:
            raise RunnerError(f"{repo_name} has no pool of environment {env!r}")
        return found[0]
    if len(mine) > 1:
        raise RunnerError(f"{repo_name} has pools {', '.join(p.env for p in mine)}: say which with --env")
    return mine[0]


def _slug(ws, repo_name: str) -> str:
    s = runners.slug(ws.repos[repo_name].remote)
    if not s:
        raise RunnerError(f"{repo_name}: its remote is not a repository whose Actions `gh` can reach")
    return s


def route_value(env) -> str:
    return json.dumps(env.all_labels, separators=(",", ":"))


def variables(ex, slug: str) -> dict[str, str] | None:
    code, out = ex(["gh", "variable", "list", "--repo", slug, "--json", "name,value"])
    if code != 0:
        return None
    try:
        return {v["name"]: v["value"] for v in json.loads(out or "[]")}
    except (ValueError, TypeError, KeyError):
        return None


def routed(value: str | None, env) -> str:
    """local | hosted | elsewhere: where a pool's variable sends its jobs."""
    if value is None:
        return "hosted"
    try:
        labels = json.loads(value)
    except ValueError:
        return "elsewhere"
    if isinstance(labels, list) and {str(x).lower() for x in labels} <= {x.lower() for x in env.all_labels} and labels:
        return "local"
    return "elsewhere"


def route(ws, repo_name: str, target: str, env: str | None = None, yes: bool = False, ex=execute) -> list[str]:
    """Point a pool's jobs at this workspace's runners (`local`) or back at the hosted runner (`hosted`).

    This changes a repository setting, so without `yes` it only says what it would do."""
    pool = _pool(ws, repo_name, env)
    environment = runners.envs(ws)[pool.env]
    slug = _slug(ws, repo_name)
    current = variables(ex, slug)
    if current is None:
        raise RunnerError(f"{repo_name}: cannot read {slug}'s Actions variables with gh")
    now = current.get(pool.variable)
    value = route_value(environment)
    if target == "local":
        if now == value:
            return [f"{repo_name}: {pool.variable} already routes {pool.env} jobs to local runners"]
        what = f"set {slug}'s Actions variable {pool.variable} to {value}"
        cmd = ["gh", "variable", "set", pool.variable, "--repo", slug, "--body", value]
        after = (f"{pool.env} jobs whose runs-on follows {pool.variable} now wait for a local runner: "
                 f"`foreman runners up {repo_name}`")
    else:
        if now is None:
            return [f"{repo_name}: {pool.variable} is not set: {pool.env} jobs already run on {pool.hosted}"]
        what = f"delete {slug}'s Actions variable {pool.variable} (now {now})"
        cmd = ["gh", "variable", "delete", pool.variable, "--repo", slug]
        after = f"{pool.env} jobs whose runs-on follows {pool.variable} now run on {pool.hosted}"
    if not yes:
        return [f"{repo_name}: would {what}", "nothing changed: this is a repository setting, add --yes to change it"]
    code, out = ex(cmd)
    if code != 0:
        raise RunnerError(f"{repo_name}: could not {what}: {_last(out)}")
    return [f"{repo_name}: done: {what}", f"{repo_name}: {after}",
            f"{repo_name}: runs already queued keep the runner they were queued for"]


# --- the workflow change, as a branch and (on request) a pull request --------------------------------------------

WORKFLOW_BRANCH = "foreman/runners"
WORKFLOW_GLOB = runners.WORKFLOW_DIR + "/**"
COMMIT_SUBJECT = "CI: let jobs follow the runner routing variable"


def rewrite(text: str, candidates: list, mine: list, all_envs: dict) -> tuple[str, list[str], list[str]]:
    """(new text, lines changed, lines left alone and why) for one workflow file.

    Only a `runs-on` whose whole value is one plain scalar equal to exactly one candidate pool's `hosted` label is
    rewritten, and only that value: indentation, comment and line ending stay. Everything else is left and named."""
    lines = text.splitlines(keepends=True)
    changed: list[str] = []
    left: list[str] = []
    for number, job, value, indent, following in runners.scan(text):
        labels, shown = runners._labels(value, following, indent)
        matches = [p for p in candidates if labels and len(labels) == 1 and p.hosted.lower() == labels[0].lower()]
        if len(matches) == 1:
            raw = lines[number - 1]
            head = re.match(r"^(\s*runs-on\s*:\s*)", raw)
            rest = raw[head.end():]
            body = rest.rstrip("\r\n")
            written = runners._uncomment(body)
            lines[number - 1] = head.group(1) + matches[0].expression() + body[len(written):] + rest[len(body):]
            changed.append(f"line {number} job {job}: {shown} -> follows {matches[0].variable}")
        elif len(matches) > 1:
            left.append(f"line {number} job {job}: {shown}: pools {', '.join(p.env for p in matches)} share this "
                        "hosted label; say which with --env")
        else:
            note = runners._classify("", "", number, job, value, indent, following, mine, all_envs).note
            left.append(f"line {number} job {job}: {shown}: {note}")
    return "".join(lines), changed, left


def _git(ex, path, *args: str) -> tuple[int, str]:
    return ex(["git", "-C", str(path), *args])


def _open_workflow_pr(ws, ex, repo, slug: str, summary: str) -> list[str]:
    mode = repo.data.get("landing") or ws.data.get("landing", "pr-owner-merges")
    if mode == "local-merge" or not repo.remote:
        return [f"{repo.name}: lands by local merge: branch {WORKFLOW_BRANCH} stays local for the owner to merge"]
    code, out = _git(ex, repo.path, "push", "-u", "origin", WORKFLOW_BRANCH)
    if code != 0:
        raise RunnerError(f"{repo.name}: push failed: {_last(out)}")
    body = ("Each job that ran on a hosted runner a local pool can replace now reads its runner from a repository "
            "variable, and falls back to the same hosted runner while the variable is unset. Nothing changes "
            f"until the variable is set (`foreman runners route {repo.name} local`).\n\n{summary}\n\n"
            "Made by `foreman runners workflows`; only `runs-on` values were touched.")
    code, out = ex(["gh", "pr", "create", "--repo", slug, "--head", WORKFLOW_BRANCH, "--base", repo.default_branch,
                    "--title", COMMIT_SUBJECT, "--body", body])
    if code != 0:
        raise RunnerError(f"{repo.name}: the branch is pushed, but gh pr create failed: {_last(out)}")
    url = next((ln.strip() for ln in out.splitlines() if ln.strip().startswith("https://")), _last(out))  # gh may add a notice
    return [f"{repo.name}: opened {url} (never merged by foreman)"]


def workflows(ws, repo_name: str, env: str | None = None, open_pr: bool = False, ex=execute,
              only: list[str] | None = None) -> list[str]:
    """Prepare the workflow change on branch `foreman/runners` in a worktree of its own; with `open_pr`, push it
    and open a pull request. The main checkout, every worker's worktree and the routing variable are untouched."""
    from . import globs, ledger
    if repo_name not in ws.repos:
        raise RunnerError(f"unknown repo: {repo_name}")
    repo = ws.repos[repo_name]
    mine = runners.pools(repo)
    candidates = [_pool(ws, repo_name, env)] if env else mine
    if not mine:
        raise RunnerError(f"{repo_name} has no pools (no [runners] in repos/{repo_name}.toml)")
    slug = _slug(ws, repo_name)
    if not repo.path.is_dir():
        raise RunnerError(f"{repo_name}: {repo.path} does not exist: run `foreman sync`")
    tasks, _ = ledger.lint(ws)
    clash = [t.id for t in tasks if t.repo == repo_name and t.status in ledger.IN_FLIGHT
             and any(globs.may_overlap(w, WORKFLOW_GLOB) for w in t.writes)]
    if clash:
        raise RunnerError(f"{repo_name}: in-flight task {', '.join(clash)} may write {WORKFLOW_GLOB}: land it first")

    if _git(ex, repo.path, "rev-parse", "--verify", "--quiet", f"refs/heads/{WORKFLOW_BRANCH}")[0] == 0:
        if not open_pr:
            raise RunnerError(f"{repo_name}: branch {WORKFLOW_BRANCH} already exists: `--open` pushes it and opens "
                              "its pull request; or delete it to start again")
        return _open_workflow_pr(ws, ex, repo, slug, "")

    _git(ex, repo.path, "fetch", "-q", "origin")
    base = f"origin/{repo.default_branch}"
    if _git(ex, repo.path, "rev-parse", "--verify", "--quiet", base)[0] != 0:
        base = repo.default_branch
    tree = (ws.shared or ws.root) / ".foreman" / "run" / "runners" / "worktrees" / repo_name
    if tree.exists():
        raise RunnerError(f"{repo_name}: {tree} is in the way: remove it (`git worktree remove`) and run again")
    tree.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git(ex, repo.path, "worktree", "add", "-q", "-b", WORKFLOW_BRANCH, str(tree), base)
    if code != 0:
        raise RunnerError(f"{repo_name}: could not add a worktree from {base}: {_last(out)}")

    def abandon() -> None:
        _git(ex, repo.path, "worktree", "remove", "--force", str(tree))
        _git(ex, repo.path, "branch", "-D", WORKFLOW_BRANCH)

    lines: list[str] = []
    summary: list[str] = []
    try:
        folder = tree / runners.WORKFLOW_DIR
        files = sorted(p for p in folder.glob("*") if p.suffix in (".yml", ".yaml")) if folder.is_dir() else []
        missing = sorted(set(only or []) - {p.name for p in files})
        if missing:
            abandon()
            raise RunnerError(f"{repo_name}: no such workflow file on {base}: {', '.join(missing)}")
        files = [p for p in files if not only or p.name in only]
        all_envs = runners.envs(ws)
        any_change = False
        for path in files:
            rel = f"{runners.WORKFLOW_DIR}/{path.name}"
            with open(path, encoding="utf-8", newline="") as f:
                text = f.read()
            new, changed, left = rewrite(text, candidates, mine, all_envs)
            summary += [f"- `{rel}` {c}" for c in changed]
            lines += [f"{repo_name}: {rel} {c}" for c in changed]
            lines += [f"{repo_name}: left alone: {rel} {x}" for x in left]
            if changed:
                any_change = True
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(new)
        if not any_change:
            abandon()
            return lines + [f"{repo_name}: nothing to rewrite on {base}" + ("" if files else ": no workflows")]
        _git(ex, tree, "add", runners.WORKFLOW_DIR)
        code, out = _git(ex, tree, "commit", "-q", "-m", COMMIT_SUBJECT, "-m",
                         "Each rewritten job reads its runner from a repository variable and falls back to the "
                         "hosted runner it used before while the variable is unset.\n\n" + "\n".join(summary))
        if code != 0:
            abandon()
            raise RunnerError(f"{repo_name}: the commit failed: {_last(out)}")
        diff = _git(ex, tree, "show", "--format=", "--patch", "HEAD")[1]
    except OSError as e:
        abandon()
        raise RunnerError(f"{repo_name}: {e}")
    _git(ex, repo.path, "worktree", "remove", "--force", str(tree))
    lines += diff.splitlines()
    lines.append(f"{repo_name}: committed on branch {WORKFLOW_BRANCH} from {base}; nothing has left this machine")
    if open_pr:
        lines += _open_workflow_pr(ws, ex, repo, slug, "\n".join(summary))
    else:
        lines.append(f"{repo_name}: `foreman runners workflows {repo_name} --open` pushes it and opens the pull request")
    return lines
