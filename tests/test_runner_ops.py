import json
from datetime import datetime, timedelta, timezone

import pytest

from foreman import cli, runner_ops, runners, schema

ENV = '\n[runner_envs.build]\nimage = "local/runner-build:1"\ncaches = ["/cache"]\ncpus = 2\nmemory = "4g"\n'
CONFIG = "J" * 80   # stands for a just-in-time configuration: it must never show up in a command line or a message


def pools(count: int, name: str = "app", extra: str = "") -> str:
    return (f'remote = "https://github.com/example/{name}.git"\n[runners]\n'
            f'pools = [{{ env = "build", count = {count} }}]\n{extra}')


class World:
    """A container runtime and a forge, as far as runner_ops talks to them."""

    def __init__(self):
        self.images = {"local/runner-build:1": datetime.now(timezone.utc) - timedelta(days=3)}
        self.containers: dict[str, dict] = {}      # name -> {labels, running, created}
        self.regs: dict[str, dict[int, dict]] = {}  # slug -> id -> {name, online, busy}
        self.visibility: dict[str, str] = {}
        self.volumes: set[str] = set()
        self.calls: list[tuple[list[str], dict | None]] = []
        self.fail_run = False
        self.clock = 0

    def reg_named(self, name):
        return next(((s, i, r) for s, rs in self.regs.items() for i, r in rs.items() if r["name"] == name), None)

    def set_busy(self, name, busy=True):
        self.reg_named(name)[2]["busy"] = busy

    def ex(self, cmd, env=None):
        self.calls.append((list(cmd), env))
        return self._gh(cmd) if cmd[0] == "gh" else self._runtime(cmd, env)

    def _gh(self, cmd):
        path = next(a for a in cmd if a.startswith("repos/"))
        slug = "/".join(path.split("/")[1:3])
        regs = self.regs.setdefault(slug, {})
        if path.endswith("generate-jitconfig"):
            name = next(a for a in cmd if a.startswith("name="))[5:]
            regs[max(regs, default=0) + 1 + 100 * len(self.regs)] = {"name": name, "online": False, "busy": False}
            return 0, CONFIG
        if "DELETE" in cmd:
            rid = int(path.rsplit("/", 1)[1])
            if rid not in regs or regs[rid]["busy"]:
                return 1, "HTTP 422"
            del regs[rid]
            return 0, ""
        if path.endswith("actions/runners"):
            return 0, "\n".join(f"{i} {r['name']} {'online' if r['online'] else 'offline'} {str(r['busy']).lower()}"
                                for i, r in regs.items())
        return 0, f"{self.visibility.get(slug, 'private')} true"

    def _runtime(self, cmd, env):
        verb = cmd[1]
        if verb == "version":
            return 0, "linux"
        if cmd[1:3] == ["image", "inspect"]:
            made = self.images.get(cmd[3])
            return (0, json.dumps([{"Created": made.isoformat().replace("+00:00", "Z")}])) if made else (1, "not found")
        if verb == "ps":
            want = next(a for a in cmd if a.startswith("label=foreman.workspace="))[6:]
            rows = [json.dumps({"Names": n, "State": "running" if c["running"] else "exited",
                                "CreatedAt": c["created"], "Labels": "x.meta={\"a\":1,\"b\":2}," + ",".join(c["labels"])})
                    for n, c in self.containers.items() if want in c["labels"]]
            return 0, "\n".join(rows)
        if verb == "run":
            if self.fail_run:
                return 125, "boom"
            name = cmd[cmd.index("--name") + 1]
            self.clock += 1
            self.containers[name] = {"labels": [cmd[i + 1] for i, a in enumerate(cmd) if a == "--label"],
                                     "running": True, "created": f"2026-01-01 00:00:{self.clock:02d}"}
            self.volumes |= {cmd[i + 1].split(":")[0] for i, a in enumerate(cmd) if a == "-v"}
            found = self.reg_named(name)
            if found:
                found[2]["online"] = True
            return 0, "id"
        if verb in ("stop", "rm"):
            self.containers.pop(cmd[-1], None)
            return 0, cmd[-1]
        if cmd[1:3] == ["volume", "list"]:
            return 0, "\n".join(json.dumps({"Name": v}) for v in sorted(self.volumes))
        if cmd[1:3] == ["volume", "remove"]:
            self.volumes.discard(cmd[3])
            return 0, ""
        raise AssertionError(f"unexpected command {cmd}")

    def runtime(self, name="wslc"):
        return runner_ops.Runtime(name, name, self.ex)

    def live(self, repo="app"):
        return sorted(n for n, c in self.containers.items() if f"foreman.repo={repo}" in c["labels"] and c["running"])


@pytest.fixture
def host(workspace):
    f = workspace.root / "workspace.toml"
    f.write_text(f.read_text(encoding="utf-8") + ENV, encoding="utf-8")
    workspace.write_repo(extra=pools(2))
    (workspace.root / ".foreman").mkdir(exist_ok=True)
    workspace.local = lambda text: (workspace.root / ".foreman" / "local.toml").write_text(text, encoding="utf-8")
    workspace.local("[runners]\nhost = true\nmax_running = 3\n")
    return workspace


def up(host, world, *names, **kw):
    return runner_ops.up(host.load(), world.runtime(), world.ex, list(names) or None, **kw)


def test_up_fills_the_pool_and_a_second_pass_does_nothing(host):
    world = World()
    lines, ok = up(host, world)
    assert ok and len(lines) == 2 and all("start a build runner" in ln for ln in lines)
    names = world.live()
    tag = runner_ops.machine_tag()
    assert len(names) == 2 and all(n.startswith(f"fm-test-ws-build-{tag}-") for n in names)
    run = next(c for c, _ in world.calls if c[1] == "run")
    assert ["--label", "foreman.repo=app"] == run[run.index("foreman.repo=app") - 1:][:2]
    assert "--rm" in run and ["--pull", "never"] == run[run.index("--pull"):][:2]
    assert ["--cpus", "2"] == run[run.index("--cpus"):][:2] and ["--memory", "4g"] == run[run.index("--memory"):][:2]
    assert any(a.endswith(":/cache") for a in run) and "--privileged" not in run
    jit = next(c for c, _ in world.calls if c[0] == "gh" and "POST" in c)
    assert {"labels[]=self-hosted", "labels[]=foreman", "labels[]=foreman-build"} <= set(jit)
    assert up(host, world) == ([], True)


def test_the_configuration_travels_only_in_the_child_environment(host, capsys):
    world = World()
    lines, _ = up(host, world)
    for cmd, env in world.calls:
        assert CONFIG not in " ".join(cmd)
        if cmd[1] == "run":
            assert env == {runner_ops.JIT_ENV: CONFIG} and ["-e", runner_ops.JIT_ENV] == cmd[cmd.index("-e"):][:2]
        else:
            assert env is None
    assert CONFIG not in "\n".join(lines) + capsys.readouterr().out
    assert not list((host.root / ".foreman").rglob("*.down")) and CONFIG not in "".join(
        p.read_text(encoding="utf-8", errors="replace") for p in host.root.rglob("*") if p.is_file())


def test_dry_run_changes_nothing(host):
    world = World()
    lines, ok = up(host, world, dry_run=True)
    assert ok and len(lines) == 2 and all("would start" in ln for ln in lines)
    assert not world.containers and not any(c[0] == "gh" and "POST" in c for c, _ in world.calls)


def test_max_running_fills_every_pool_once_before_any_twice(host, make_repo):
    host.write_repo(name="lib", path=make_repo("lib"), extra=pools(2, "lib"))
    world = World()
    lines, ok = up(host, world)
    assert ok and len(world.live("app")) == 2 and len(world.live("lib")) == 1
    assert any("lib: pool build is short (1 of 2): max_running is 3" in ln for ln in lines)


def test_a_missing_image_names_the_build_command_and_registers_nothing(host):
    world = World()
    world.images.clear()
    lines, ok = up(host, world)
    assert not ok and "foreman runners build build" in lines[0] and len(lines) == 1
    assert not any(c[0] == "gh" and "POST" in c for c, _ in world.calls)


def test_a_failed_start_takes_its_registration_back(host):
    world = World()
    world.fail_run = True
    lines, ok = up(host, world)
    assert not ok and "could not start a build runner: boom" in lines[0]
    assert world.regs["example/app"] == {}


def test_a_public_repo_is_refused_unless_it_says_so(host):
    world = World()
    world.visibility["example/app"] = "public"
    lines, ok = up(host, world)
    assert not ok and "refused" in lines[0] and "allow_public" in lines[0] and not world.containers
    host.write_repo(extra=pools(1, extra="allow_public = true\n"))
    assert up(host, world)[1] and len(world.live()) == 1


def test_a_lowered_count_stops_idle_runners_newest_first_and_never_a_busy_one(host):
    world = World()
    up(host, world)
    old, new = sorted(world.live(), key=lambda n: world.containers[n]["created"])
    host.write_repo(extra=pools(1))
    lines, ok = up(host, world)
    assert ok and world.live() == [old] and f"stop idle build runner {new}" in lines[0]
    world.set_busy(old)
    host.write_repo(extra=pools(0))
    assert up(host, world) == ([], True) and world.live() == [old]


def test_down_stops_idle_leaves_busy_and_up_skips_until_named(host):
    world = World()
    up(host, world)
    busy, idle = world.live()
    world.set_busy(busy)
    ws = host.load()
    lines = runner_ops.down(ws, world.runtime(), world.ex)
    assert world.live() == [busy] and any(f"left {busy} to finish" in ln for ln in lines)
    assert lines[-1] == "app: down, 1 still working"
    assert [r["name"] for r in world.regs["example/app"].values()] == [busy]
    assert up(host, world) == ([], True) and world.live() == [busy]      # watch does not undo a down
    assert runner_ops.status(ws, world.runtime(), world.ex)["pools"][0]["why"].startswith("down")
    lines, ok = up(host, world, "app")                                    # by name: up again
    assert ok and len(world.live()) == 2


def test_down_now_and_volumes(host):
    world = World()
    up(host, world)
    world.set_busy(world.live()[0])
    ws = host.load()
    lines = runner_ops.down(ws, world.runtime(), world.ex, volumes=True)
    assert any("caches kept" in ln for ln in lines) and world.volumes
    lines = runner_ops.down(ws, world.runtime(), world.ex, now=True, volumes=True)
    assert world.live() == [] and not world.volumes and any("removed cache volume" in ln for ln in lines)


def test_prune_removes_only_this_machines_leftovers(host):
    world = World()
    up(host, world)
    kept, orphan = world.live()
    tag = runner_ops.machine_tag()
    other = "0000" if tag != "0000" else "1111"
    regs = world.regs["example/app"]
    del regs[world.reg_named(orphan)[1]]                                   # a container whose registration is gone
    regs[901] = {"name": f"fm-test-ws-build-{tag}-deadbeef", "online": False, "busy": False}    # ours, dead
    regs[902] = {"name": f"fm-test-ws-build-{other}-deadbeef", "online": False, "busy": False}  # another host's
    regs[903] = {"name": "someone-elses-runner", "online": False, "busy": False}
    ws = host.load()
    assert len(runner_ops.prune(ws, world.runtime(), world.ex, dry_run=True)) == 2 and 901 in regs
    lines = runner_ops.prune(ws, world.runtime(), world.ex)
    assert len(lines) == 2 and world.live() == [kept]
    assert sorted(r["name"] for r in regs.values()) == sorted(
        [kept, f"fm-test-ws-build-{other}-deadbeef", "someone-elses-runner"])


def test_status(host):
    world = World()
    ws = host.load()
    s = runner_ops.status(ws, world.runtime(), world.ex)
    assert s["pools"] == [{"repo": "app", "env": "build", "wanted": 2, "idle": 0, "busy": 0, "starting": 0,
                           "short": 2, "why": "`foreman runners up` starts them"}]
    up(host, world)
    world.set_busy(world.live()[0])
    s = runner_ops.status(ws, world.runtime(), world.ex)
    assert (s["runtime"], s["running"], s["max_running"]) == ("wslc", 2, 3)
    assert (s["pools"][0]["idle"], s["pools"][0]["busy"], s["pools"][0]["short"]) == (1, 1, 0)
    assert "app build: wanted 2: 1 idle, 1 busy" in runner_ops.status_lines(s)[1]


def test_only_a_hosting_machine_acts(host, capsys):
    host.local("[runners]\nhost = false\n")
    with pytest.raises(runner_ops.RunnerError):
        up(host, World())
    assert cli.main(["-w", str(host.root), "runners", "up"]) == 0
    assert "hosts no runners" in capsys.readouterr().out
    host.local('[runners]\nhost = true\n')
    with pytest.raises(runner_ops.RunnerError, match="unknown repo"):
        up(host, World(), "ghost")


def test_build_builds_or_pulls(host):
    ran = []
    stream = lambda cmd: ran.append(cmd) or 0   # noqa: E731
    ws = host.load()
    assert runner_ops.build(ws, World().runtime(), None, stream) == [("build", 0)]
    assert ran == [["wslc", "pull", "local/runner-build:1"]]
    (host.root / "runners" / "build").mkdir(parents=True)
    (host.root / "runners" / "build" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    f = host.root / "workspace.toml"
    f.write_text(f.read_text(encoding="utf-8") + 'build = "runners/build"\n', encoding="utf-8")
    ws = host.load()
    runner_ops.build(ws, World().runtime("docker"), ["build"], stream)
    assert ran[-1][:4] == ["docker", "build", "-t", "local/runner-build:1"] and ran[-1][4].endswith("build")
    with pytest.raises(runner_ops.RunnerError):
        runner_ops.build(ws, World().runtime(), ["nope"], stream)


def test_image_checks(host):
    world = World()
    ws = host.load()
    assert runner_ops.image_checks(ws, world.runtime())[0][0] == "ok"
    world.images["local/runner-build:1"] = datetime.now(timezone.utc) - timedelta(days=45)
    status, _, detail = runner_ops.image_checks(ws, world.runtime())[0]
    assert status == "warn" and "45 days old" in detail
    world.images.clear()
    assert runner_ops.image_checks(ws, world.runtime())[0][0] == "fail"


def test_dind_and_socket_reach_the_run_command(host):
    f = host.root / "workspace.toml"
    f.write_text(f.read_text(encoding="utf-8") + 'docker = "dind"\ncommand = ["/start.sh"]\n', encoding="utf-8")
    world = World()
    runner_ops.up(host.load(), world.runtime("docker"), world.ex)
    run = next(c for c, _ in world.calls if c[1] == "run")
    assert "--privileged" in run and run[-2:] == ["local/runner-build:1", "/start.sh"]
    assert runners.resolve_runtime(host.load(), lambda *c: world.ex(list(c)), lambda e: e)[0] == "docker"


def test_command_is_a_known_key():
    ok = {"name": "x", "engine": "1", "runner_envs": {"b": {"image": "i", "command": ["./run.sh"]}}}
    assert schema.validate(ok, "workspace") == []
    ok["runner_envs"]["b"]["command"] = "run"
    assert schema.validate(ok, "workspace")
