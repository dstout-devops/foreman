from datetime import datetime, timezone

from foreman import ledger


def errors(findings):
    return [f for f in findings if f.level == "error"]


def messages(findings):
    return "\n".join(str(f) for f in findings)


def test_clean_ledger(workspace):
    workspace.task("a", writes=["src/a.py"])
    workspace.task("b", status="draft")
    tasks, findings = ledger.lint(workspace.load())
    assert len(tasks) == 2
    assert not errors(findings), messages(findings)


def test_schema_and_identity_errors(workspace):
    workspace.task("a", status="sleeping")
    p = workspace.task("b")
    p.rename(p.with_name("c.md"))
    _, findings = ledger.lint(workspace.load())
    text = messages(errors(findings))
    assert "'sleeping' is not one of" in text
    assert "must equal the file name 'c'" in text


def test_unknown_repo_profile_and_dependency(workspace):
    workspace.task("a", repo="ghost", profile="nope", depends_on=["zzz"])
    _, findings = ledger.lint(workspace.load())
    text = messages(errors(findings))
    assert "unknown repo 'ghost'" in text
    assert "unknown profile 'nope'" in text
    assert "depends_on unknown task 'zzz'" in text


def test_overlapping_writes_in_flight(workspace):
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/net/**"])
    workspace.task("b", status="review", branch="b2", writes=["src/net/codec.py"])
    workspace.task("c", status="ready", writes=["src/net/**"])  # not in flight: no clash
    _, findings = ledger.lint(workspace.load())
    clashes = [f for f in errors(findings) if "may overlap" in f.message]
    assert len(clashes) == 1 and "b's" in clashes[0].message


def test_overlap_chained_by_depends_on_is_not_an_error(workspace):
    workspace.task("a", status="review", branch="b1", writes=["src/net/**"])
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["src/net/codec.py"], depends_on=["a"])
    _, findings = ledger.lint(workspace.load())
    assert not [f for f in errors(findings) if "may overlap" in f.message], messages(findings)
    assert "in flight while dependency 'a' is 'review'" in messages(findings)


def test_overlap_chained_transitively_is_not_an_error(workspace):
    workspace.task("a", status="review", branch="b1", writes=["src/net/**"])
    workspace.task("m", status="done", writes=["docs/**"], depends_on=["a"])
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["src/net/codec.py"], depends_on=["m"])
    _, findings = ledger.lint(workspace.load())
    assert not [f for f in errors(findings) if "may overlap" in f.message], messages(findings)


def test_depends_on_cycle_does_not_hang_and_still_counts_as_chained(workspace):
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/**"], depends_on=["b"])
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["src/x.py"], depends_on=["a"])
    _, findings = ledger.lint(workspace.load())
    assert not [f for f in errors(findings) if "may overlap" in f.message]


def test_disjoint_writes_are_fine(workspace):
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/net/**"])
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["docs/**"])
    _, findings = ledger.lint(workspace.load())
    assert not errors(findings), messages(findings)


def test_max_writers(workspace):
    workspace.write_repo(max_writers=1)
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/a/**"])
    workspace.task("b", status="claimed", writer="s2", writes=["docs/**"])
    _, findings = ledger.lint(workspace.load())
    assert "exceed max_writers = 1" in messages(errors(findings))


def test_writing_task_must_declare_writes(workspace):
    workspace.task("a", status="working", writer="s1", branch="b1")
    _, findings = ledger.lint(workspace.load())
    assert "must declare `writes`" in messages(errors(findings))


def test_resource_capacity(workspace):
    ws_toml = workspace.root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace(
        "[resources]", '[resources]\neditor = { capacity = 1 }'), encoding="utf-8")
    workspace.write_repo(extra='uses_resources = [{ resource = "editor", globs = ["src/ui/**"] }]\n')
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/ui/a/**"])
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["src/ui/b/**"])
    _, findings = ledger.lint(workspace.load())
    assert "resource 'editor': 2 tasks" in messages(errors(findings))


def test_expired_lease_and_total_writers_warn(workspace):
    ws_toml = workspace.root / "workspace.toml"
    ws_toml.write_text(ws_toml.read_text(encoding="utf-8").replace(
        "warn_total_writers = 4", "warn_total_writers = 1"), encoding="utf-8")
    workspace.task("a", status="working", writer="s1", branch="b1", writes=["src/a/**"],
                   lease_until="2026-01-01T00:00:00Z")
    workspace.task("b", status="working", writer="s2", branch="b2", writes=["docs/**"])
    _, findings = ledger.lint(workspace.load(), now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    warns = messages([f for f in findings if f.level == "warn"])
    assert "lease expired" in warns
    assert "exceed warn_total_writers = 1" in warns


def test_board_is_deterministic_and_grouped(workspace):
    workspace.task("b", status="blocked", blocked_on="owner: pick a name")
    workspace.task("a", status="working", writer="s1", branch="feat/a", writes=["src/a/**"])
    workspace.task("d", status="done", updated="2026-12-01T00:00:00Z")
    ws = workspace.load()
    tasks, _ = ledger.lint(ws)
    one = ledger.board(ws, tasks)
    two = ledger.board(ws, list(reversed(tasks)))
    assert one == two
    assert one.startswith(ledger.BOARD_HEADER)
    assert one.index("## Blocked on someone (1)") < one.index("## In flight (1)")
    assert "owner: pick a name" in one
    assert "| app | 1 | 2 |" in one
    assert "- d (app)" in one


def test_board_check(workspace):
    ws = workspace.load()
    tasks, _ = ledger.lint(ws)
    text = ledger.board(ws, tasks)
    ledger.write_board(ws, text)
    assert ledger.board_is_current(ws, text)
    workspace.task("new")
    tasks, _ = ledger.lint(ws)
    assert not ledger.board_is_current(ws, ledger.board(ws, tasks))
