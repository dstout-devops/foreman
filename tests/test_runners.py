import json

import pytest

from foreman import cli, doctor, runners, schema
from foreman.config import ConfigError

ENV = '\n[runner_envs.build]\nimage = "local/runner-build:1"\n'
POOLS = 'remote = "https://github.com/example/app.git"\n[runners]\npools = [{ env = "build", count = 2 }]\n'


def _ws_toml(workspace, extra: str) -> None:
    f = workspace.root / "workspace.toml"
    f.write_text(f.read_text(encoding="utf-8") + extra, encoding="utf-8")


def _local(workspace, text: str) -> None:
    d = workspace.root / ".foreman"
    d.mkdir(exist_ok=True)
    (d / "local.toml").write_text(text, encoding="utf-8")


def _workflow(workspace, text: str, name: str = "ci.yml") -> None:
    d = workspace.repo_path / ".github" / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")


def _problems(workspace) -> str:
    with pytest.raises(ConfigError) as e:
        workspace.load()
    return "\n".join(e.value.problems)


@pytest.fixture
def hosted(workspace):
    """One environment, one pool on `app`, and this machine hosting it."""
    _ws_toml(workspace, ENV)
    workspace.write_repo(extra=POOLS)
    _local(workspace, "[runners]\nhost = true\nmax_running = 3\n")
    return workspace


def test_a_workspace_without_runners_is_unchanged(workspace):
    ws = workspace.load()
    assert runners.envs(ws) == {} and runners.hosted_repos(ws) == []
    assert runners.doctor(ws, None, None) == [] and runners.lint_warnings(ws) == []


def test_model_defaults(hosted):
    ws = hosted.load()
    env = runners.envs(ws)["build"]
    assert env.all_labels == ["self-hosted", "foreman", "foreman-build"] and env.docker == "none"
    (pool,) = runners.pools(ws.repos["app"])
    assert (pool.count, pool.variable, pool.hosted) == (2, "RUNS_ON_BUILD", "ubuntu-latest")
    assert pool.expression() == "${{ fromJSON(vars.RUNS_ON_BUILD || '\"ubuntu-latest\"') }}"
    assert runners.hosted_repos(ws) == ["app"] and runners.host(ws).max_running == 3


def test_hosting_is_a_machine_fact(hosted):
    (hosted.root / ".foreman" / "local.toml").unlink()
    ws = hosted.load()
    assert runners.hosted_repos(ws) == []
    assert runners.doctor(ws, None, None)[0][2].startswith("this machine hosts no runners")


def test_schemas_reject_unknown_and_wrong_keys():
    env = {"name": "x", "engine": ">=0.1", "runner_envs": {"b": {"image": "i", "docker": "host", "colour": 1}}}
    errs = "\n".join(schema.validate(env, "workspace"))
    assert "unknown key 'colour'" in errs and "'host' is not one of" in errs
    assert any("missing required key 'image'" in e
               for e in schema.validate({"name": "x", "engine": "1", "runner_envs": {"b": {}}}, "workspace"))
    assert any("missing required key 'pools'" in e for e in schema.validate({"runners": {}}, "repo"))
    assert any("below 0" in e for e in schema.validate({"runners": {"pools": [{"env": "b", "count": -1}]}}, "repo"))
    assert any("does not match" in e
               for e in schema.validate({"runners": {"pools": [{"env": "b", "variable": "runs_on"}]}}, "repo"))
    assert any("not one of" in e for e in schema.validate({"runners": {"runtime": "podman"}}, "local"))
    assert schema.validate({"runners": {"pools": []}}, "repo-override")  # a repo does not grant itself runners


@pytest.mark.parametrize("env, needle", [
    ('[runner_envs.Build]\nimage = "i"\n', "the name must match"),
    ('[runner_envs.a]\nimage = "i"\nlabels = ["self-hosted"]\n', "on every runner already"),
    ('[runner_envs.a]\nimage = "i"\nlabels = ["ubuntu-latest"]\n', "hosted runner's name"),
    ('[runner_envs.a]\nimage = "i"\nlabels = ["x"]\n[runner_envs.b]\nimage = "i"\nlabels = ["X"]\n', "selects one"),
    ('[runner_envs.a]\nimage = "i"\ndocker = "socket"\n', "allow_host_docker"),
    ('[runner_envs.a]\nimage = "i"\ncpus = 0\n', "cpus must be above 0"),
    ('[runner_envs.a]\nimage = "i"\ncaches = ["cache"]\n', "absolute path inside the container"),
    ('[runner_envs.a]\nimage = "i"\nbuild = "runners/a"\n', "has no Dockerfile"),
])
def test_environment_cross_checks(workspace, env, needle):
    _ws_toml(workspace, "\n" + env)
    assert needle in _problems(workspace)


def test_socket_is_allowed_when_said_twice(workspace):
    _ws_toml(workspace, '\n[runner_envs.a]\nimage = "i"\ndocker = "socket"\nallow_host_docker = true\n')
    (workspace.root / "runners" / "a").mkdir(parents=True)
    workspace.load()


@pytest.mark.parametrize("repo, needle", [
    ('[runners]\npools = [{ env = "build" }]\n', "no remote"),
    ('remote = "https://example.com/a.git"\n[runners]\npools = []\n', "pools is empty"),
    ('remote = "https://example.com/a.git"\n[runners]\npools = [{ env = "nope" }]\n', "not a [runner_envs] table"),
    ('remote = "https://example.com/a.git"\n[runners]\npools = [{ env = "build" }, { env = "build" }]\n',
     "one pool per environment"),
    ('remote = "https://example.com/a.git"\n[runners]\n'
     'pools = [{ env = "build", variable = "V" }, { env = "other", variable = "V" }]\n', "share the variable"),
])
def test_pool_cross_checks(workspace, repo, needle):
    _ws_toml(workspace, ENV + '[runner_envs.other]\nimage = "i"\n')
    workspace.write_repo(extra=repo)
    assert needle in _problems(workspace)


def test_local_file_names_only_known_repos_with_pools(hosted):
    _local(hosted, '[runners]\nhost = true\nrepos = ["ghost"]\n')
    assert "runners.repos names 'ghost'" in _problems(hosted)
    hosted.write_repo(extra="")
    _local(hosted, '[runners]\nhost = true\nrepos = ["app"]\n')
    ws = hosted.load()
    assert any("has no pools" in w for w in ws.warnings) and runners.hosted_repos(ws) == []


WORKFLOW = """\
name: ci
on: [push]
env:
  runs-on: not-a-job
jobs:
  plain:
    runs-on: ubuntu-latest   # the usual
    steps: []
  quoted:
    runs-on: "ubuntu-latest"
  local:
    runs-on: [self-hosted, foreman-build]
  block:
    runs-on:
      - self-hosted
      - foreman-build
    steps:
      - run: echo runs-on: nothing
  routed:
    runs-on: ${{ fromJSON(vars.RUNS_ON_BUILD || '"ubuntu-latest"') }}
  matrix:
    runs-on: ${{ matrix.os }}
  other-hosted:
    runs-on: windows-2025
  lost:
    runs-on: [self-hosted, gpu]
  group:
    runs-on:
      group: big
  called:
    uses: ./.github/workflows/other.yml
"""


def test_scan_classifies_every_job(hosted):
    _workflow(hosted, WORKFLOW)
    jobs, notes = runners.check(hosted.load())
    assert notes == []
    kinds = {j.job: j.kind for j in jobs}
    assert kinds == {"plain": "hosted", "quoted": "hosted", "local": "pool", "block": "pool", "routed": "pool",
                     "matrix": "unreadable", "other-hosted": "hosted", "lost": "unmatched", "group": "unreadable"}
    by = {j.job: j for j in jobs}
    assert by["plain"].line == 7 and by["plain"].value == "ubuntu-latest"
    assert by["plain"].suggest == "${{ fromJSON(vars.RUNS_ON_BUILD || '\"ubuntu-latest\"') }}"
    assert by["other-hosted"].suggest == "" and "no pool's `hosted`" in by["other-hosted"].note
    assert "RUNS_ON_BUILD" in by["routed"].note and "matrix" in by["matrix"].note


def test_scan_keeps_crlf_and_yaml_suffix(hosted):
    _workflow(hosted, "jobs:\r\n  a:\r\n    runs-on: ubuntu-latest\r\n", name="win.yaml")
    (job,) = runners.check(hosted.load())[0]
    assert (job.kind, job.value, job.file) == ("hosted", "ubuntu-latest", ".github/workflows/win.yaml")


def test_check_command(hosted, capsys):
    w = ["-w", str(hosted.root)]
    assert cli.main([*w, "runners", "check"]) == 0
    assert "no workflows" in capsys.readouterr().out
    _workflow(hosted, WORKFLOW)
    assert cli.main([*w, "runners", "check", "app"]) == 1   # the `lost` job would wait for ever
    out = capsys.readouterr().out
    assert "use: runs-on: ${{ fromJSON(vars.RUNS_ON_BUILD" in out and "1 unmatched" in out
    assert cli.main([*w, "runners", "check", "--json"]) == 1
    assert len(json.loads(capsys.readouterr().out)["jobs"]) == 9
    assert cli.main([*w, "runners", "check", "ghost"]) == 2


def test_lint_warns_only_where_this_machine_hosts(hosted, capsys):
    _workflow(hosted, WORKFLOW)
    assert cli.main(["-w", str(hosted.root), "lint"]) == 0
    out = capsys.readouterr().out
    assert "job lost" in out and "job matrix" in out and "job plain" not in out
    (hosted.root / ".foreman" / "local.toml").unlink()
    cli.main(["-w", str(hosted.root), "lint"])
    assert "job lost" not in capsys.readouterr().out


def _fake(answers: dict):
    """A `run` that answers by the first two words of the command, and a `which` for the tools named."""
    calls = []

    def run(*cmd):
        calls.append(cmd)
        return answers.get(" ".join(cmd[:2]), (1, "no"))
    return run, (lambda exe: exe if any(k.split()[0] == exe for k in answers) else None), calls


def test_runtime_prefers_wslc_and_falls_back(hosted):
    ws = hosted.load()
    run, which, _ = _fake({"wslc version": (0, "wslc 3"), "docker version": (0, "linux")})
    assert runners.resolve_runtime(ws, run, which)[0] == "wslc"
    run, which, _ = _fake({"docker version": (0, "linux")})
    runtime, why = runners.resolve_runtime(ws, run, which)
    assert runtime == "docker" and "wslc is not on PATH" in why
    run, which, _ = _fake({"docker version": (0, "windows")})
    assert runners.resolve_runtime(ws, run, which)[0] is None
    assert runners.resolve_runtime(ws, *_fake({})[:2])[0] is None


def test_an_environment_with_job_docker_sends_the_machine_to_docker(hosted):
    _ws_toml(hosted, 'docker = "socket"\nallow_host_docker = true\n')
    ws = hosted.load()
    run, which, _ = _fake({"wslc version": (0, "wslc 3"), "docker version": (0, "linux")})
    runtime, why = runners.resolve_runtime(ws, run, which)
    assert runtime == "docker" and "no host Docker socket" in why
    _local(hosted, '[runners]\nhost = true\nruntime = "wslc"\n')
    assert runners.resolve_runtime(hosted.load(), run, which)[0] is None   # a named runtime is never swapped


def test_doctor_lines(hosted):
    ws = hosted.load()
    run, which, calls = _fake({"wslc version": (0, "wslc 3"), "gh api": (0, "private true")})
    lines = {name: (status, detail) for status, name, detail in runners.doctor(ws, run, which)}
    assert lines["runners runtime"][0] == "ok" and lines["runners capacity"] == ("ok", "pools want 2, max_running is 3")
    assert lines["runners app"][0] == "ok" and "example/app is private" in lines["runners app"][1]
    assert all(c[:2] != ("gh", "api") or c[2] == "repos/example/app" for c in calls)

    def status(answer):
        run, which, _ = _fake({"wslc version": (0, "x"), "gh api": answer})
        return {n: s for s, n, _ in runners.doctor(ws, run, which)}["runners app"]
    assert status((0, "public true")) == "fail"      # public, no allow_public
    assert status((0, "private false")) == "fail"    # no admin right
    assert status((1, "HTTP 404")) == "warn"


def test_doctor_allows_public_when_the_repo_says_so_and_warns_on_capacity(hosted):
    hosted.write_repo(extra=POOLS.replace("count = 2", "count = 5") + "allow_public = true\n")
    run, which, _ = _fake({"wslc version": (0, "x"), "gh api": (0, "public true")})
    lines = {n: (s, d) for s, n, d in runners.doctor(hosted.load(), run, which)}
    assert lines["runners app"][0] == "ok" and "allowed by allow_public" in lines["runners app"][1]
    assert lines["runners capacity"][0] == "warn"


def test_doctor_run_includes_runner_lines(hosted, monkeypatch):
    monkeypatch.setattr(doctor, "_run", lambda *cmd: (0, "private true") if cmd[:2] == ("gh", "api") else (1, ""))
    monkeypatch.setattr(doctor.shutil, "which", lambda exe: exe if exe in ("gh", "git") else None)
    names = [c.name for c in doctor.run(hosted.load(), claude_json=hosted.root / "none.json")]
    assert "runners runtime" in names and "runners app" in names


def test_slug():
    assert runners.slug("https://github.com/example/app.git") == "example/app"
    assert runners.slug("git@github.com:example/app") == "example/app"
    assert runners.slug("https://example.com/x/y.git") is None and runners.slug(None) is None


def test_workers_cannot_touch_runners(workspace, capsys):
    assert cli.main(["-w", str(workspace.root), "explain", "--repo", "app", "--json"]) == 0
    deny = json.loads(capsys.readouterr().out)["permissions"]["deny"]
    assert {"Bash(foreman runners *)", "PowerShell(foreman runners *)", "Bash(gh api *actions/runners*)",
            "Bash(gh variable *)"} <= set(deny)
