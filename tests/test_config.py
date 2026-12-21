import pytest

from foreman import schema
from foreman.config import ConfigError, load


def test_fresh_workspace_loads(workspace):
    ws = workspace.load()
    assert ws.name == "test-ws"
    assert set(ws.profiles) == {"worker-default", "worker-readonly", "worker-small"}
    assert set(ws.repos) == {"app"}
    assert ws.repos["app"].max_writers == 2


def test_schema_rejects_unknown_and_wrong_types():
    errs = schema.validate({"name": "x", "engine": ">=0.1", "colour": "red", "warn_total_writers": "4"}, "workspace")
    assert any("unknown key 'colour'" in e for e in errs)
    assert any("warn_total_writers: expected integer" in e for e in errs)


def test_schema_follows_refs_into_common():
    errs = schema.validate({"path": "x", "tiers": {"rules": [{"glob": "a/**", "tier": "slow"}]}}, "repo")
    assert errs and "not one of" in errs[0]


def test_bool_is_not_an_integer():
    assert schema.validate({"path": "x", "max_writers": True}, "repo")


def test_bad_repo_file_is_reported(workspace):
    (workspace.root / "repos" / "bad.toml").write_text('path = "x"\nmax_writers = -1\n', encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("repos/bad.toml" in p and "below 0" in p for p in e.value.problems)


def test_invalid_toml_is_reported(workspace):
    (workspace.root / "repos" / "broken.toml").write_text("path = \n", encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("broken.toml: invalid TOML" in p for p in e.value.problems)


def test_unknown_resource_and_profile(workspace):
    workspace.write_repo(extra='profile = "nope"\nuses_resources = [{ resource = "gpu", globs = ["src/**"] }]\n')
    with pytest.raises(ConfigError) as e:
        workspace.load()
    joined = "\n".join(e.value.problems)
    assert "profile 'nope'" in joined and "resource 'gpu'" in joined


def test_profile_extends_merges(workspace):
    ws = workspace.load()
    ro = ws.resolved_profile("worker-readonly")
    assert ro["role"] == "worker"                    # inherited
    assert ro["model"] == "sonnet"                   # overridden
    assert "Edit" in ro["disallowed_tools"]
    assert ro["_chain"] == ["worker-readonly", "worker-default"]


def test_profile_cycle_is_an_error(workspace):
    (workspace.root / "profiles" / "a.toml").write_text('extends = "b"\n', encoding="utf-8")
    (workspace.root / "profiles" / "b.toml").write_text('extends = "a"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("cycle" in p for p in e.value.problems)


def test_repo_override_wins_for_tiers_only(workspace):
    override = workspace.repo_path / ".foreman" / "repo.toml"
    override.parent.mkdir()
    override.write_text('escalate = ["infra/**"]\n[tiers]\nunknown = "seam"\n', encoding="utf-8")
    repo = workspace.load().repos["app"]
    assert repo.escalate == ["infra/**"]
    assert repo.tiers == {"unknown": "seam"}
    assert repo.max_writers == 2                     # still from the workspace
    assert repo.source_of("tiers") == override
    assert repo.source_of("max_writers") == workspace.root / "repos" / "app.toml"


def test_repo_override_cannot_set_caps(workspace):
    override = workspace.repo_path / ".foreman" / "repo.toml"
    override.parent.mkdir()
    override.write_text("max_writers = 9\n", encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert any("unknown key 'max_writers'" in p for p in e.value.problems)


def test_missing_repo_path_is_a_warning(workspace, tmp_path):
    workspace.write_repo("ghost", path=tmp_path / "nowhere")
    ws = workspace.load()
    assert any("ghost.toml: path" in w for w in ws.warnings)


@pytest.mark.parametrize("path, line, hint", [
    ("profiles/worker-default.toml", "max_turns = 200", "max_hours"),
    ("profiles/worker-default.toml", "max_budget_usd = 5", "max_hours"),
    ("profiles/worker-default.toml", 'plugins = ["x"]', "plugin_dir"),
    ("repos/app.toml", 'worktree = { setup = "make" }', "`base`"),
    ("workspace.toml", "rotate_on_milestone = true", "/foreman:rotate"),
])
def test_a_removed_key_says_what_to_do(workspace, path, line, hint):
    f = workspace.root / path
    text = f.read_text(encoding="utf-8")
    text = text.replace("[rotation]\n", f"[rotation]\n{line}\n") if "rotate" in line else f"{line}\n{text}"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        workspace.load()
    assert len(e.value.problems) == 1
    assert f"{line.split(' ')[0]!r} was removed: delete it" in e.value.problems[0] and hint in e.value.problems[0]
