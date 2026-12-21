from foreman import perms


def test_commands_expand_to_both_shells():
    out = perms.expand({"deny_commands": ["make clean*"], "allow": ["Read(./src/**)"]})
    assert out["deny"] == ["Bash(make clean*)", "PowerShell(make clean*)"]
    assert out["allow"] == ["Read(./src/**)"]


def test_baseline_denies_push_and_merge():
    deny = perms.expand(perms.baseline()["permissions"])["deny"]
    assert "Bash(git push*)" in deny and "Bash(gh pr create*)" in deny
    assert "PowerShell(gh pr merge *)" in deny


def test_deny_wins_across_layers_and_sources_are_kept():
    stack = [
        ("baseline", {"deny_commands": ["rm -rf *"]}),
        ("repo", {"allow_commands": ["rm -rf *"], "allow": ["Read(./x)"]}),
        ("profile", {"ask": ["Read(./x)"], "deny": ["Read(./x)"]}),
    ]
    m = perms.merge(stack)
    lists = m.lists()
    assert "Bash(rm -rf *)" not in lists["allow"]
    assert "Read(./x)" not in lists["allow"] and "Read(./x)" not in lists["ask"]
    assert ("Read(./x)", "profile") in m.rules["deny"]
    assert ("allow", "Bash(rm -rf *)", "repo") in m.overridden


def test_layers_and_worker_settings(workspace):
    workspace.write_repo(extra='[permissions]\ndeny_commands = ["make test-all*"]\n[env]\nAPP_MODE = "ci"\n')
    ws = workspace.load()
    names = [s for s, _ in perms.layers(ws, "app")]
    assert names[0] == "engine baseline" and names[2] == "repos/app.toml"
    assert names[3].startswith("profiles/worker-default.toml")
    s = perms.worker_settings(ws, "app", task_id="t9")
    assert "Bash(make test-all*)" in s["permissions"]["deny"]
    assert "Bash(git push*)" in s["permissions"]["deny"]
    assert s["permissions"]["defaultMode"] == "auto"
    assert s["env"]["FOREMAN_ROLE"] == "worker"
    assert s["env"]["FOREMAN_TASK"] == "t9"
    assert s["env"]["APP_MODE"] == "ci"


def test_profile_chain_in_layer_name(workspace):
    ws = workspace.load()
    names = [s for s, _ in perms.layers(ws, "app", "worker-readonly")]
    assert names[3] == "profiles/worker-readonly.toml (worker-readonly < worker-default)"
