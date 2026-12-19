from pathlib import Path

import pytest

from foreman.tasks import Task, TaskFormatError, parse_text, render

TEXT = """+++
id = "t1"
title = "Fix \\"quoted\\" thing"
repo = "app"
status = "ready"
writes = ["src/a/**", "docs/x.md"]
+++

## Brief
Do the thing.

## Report
"""


def test_parse_sections_and_meta():
    t = parse_text(TEXT, Path("t1.md"))
    assert t.meta["title"] == 'Fix "quoted" thing'
    assert t.writes == ["src/a/**", "docs/x.md"]
    assert t.sections["Brief"] == "Do the thing."
    assert t.sections["Report"] == ""


def test_round_trip():
    t = parse_text(TEXT, Path("t1.md"))
    again = parse_text(render(t), Path("t1.md"))
    assert again.meta == t.meta
    assert again.sections == t.sections


def test_crlf_is_accepted():
    t = parse_text(TEXT.replace("\n", "\r\n"), Path("t1.md"))
    assert t.id == "t1"


@pytest.mark.parametrize("text,msg", [
    ("id = 1\n", "must start"),
    ("+++\nid = 'x'\n", "no closing"),
    ("+++\nid = \n+++\n", "not valid TOML"),
])
def test_format_errors(text, msg):
    with pytest.raises(TaskFormatError, match=msg):
        parse_text(text, Path("x.md"))


def test_render_orders_keys():
    t = Task(path=Path("a.md"), meta={"updated": "u", "status": "ready", "id": "a", "zz": True}, body="\n## Brief\n")
    head = render(t).split("+++")[1].strip().splitlines()
    assert head == ['id = "a"', 'status = "ready"', 'updated = "u"', "zz = true"]
