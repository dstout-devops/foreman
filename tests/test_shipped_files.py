"""Every TOML file foreman ships parses, and the ones people fill in or start from match their schema."""
import tomllib
from pathlib import Path

import pytest

from foreman import schema

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = sorted(p for top in ("src/foreman", "plugin") for p in (ROOT / top).rglob("*.toml"))


def load(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_parses(path):
    load(path)


def test_repo_template_matches_the_schema():
    data = load(ROOT / "plugin" / "skills" / "onboard" / "references" / "repo-template.toml")
    assert schema.validate(data, "repo") == []
    assert data["remote"].startswith("<")  # a value to fill in, not somebody's repository


@pytest.mark.parametrize("path", [p for p in SHIPPED if p.parent.name == "profiles"], ids=lambda p: p.stem)
def test_profile_templates_match_the_schema(path):
    assert schema.validate(load(path), "profile") == []
