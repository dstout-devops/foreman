import pytest

from foreman.globs import match, match_any, may_overlap, static_prefix


@pytest.mark.parametrize("pattern,path,expected", [
    ("docs/**", "docs/a.md", True),
    ("docs/**", "docs/x/y/z.md", True),
    ("docs/**", "src/docs/a.md", False),
    ("docs/", "docs/a/b.md", True),
    ("*.md", "README.md", True),
    ("*.md", "deep/down/NOTES.md", True),
    ("*.md", "README.mdx", False),
    ("src/*.cs", "src/a.cs", True),
    ("src/*.cs", "src/sub/a.cs", False),
    ("src/**/*.cs", "src/a.cs", True),
    ("src/**/*.cs", "src/sub/deep/a.cs", True),
    ("**/bin/**", "server/x/bin/out.dll", True),
    ("**/bin/**", "bin/out.dll", True),
    ("a?.txt", "ab.txt", True),
    ("a?.txt", "a/b.txt", False),
    ("src/{net,runtime}/**", "src/runtime/x.cs", True),
    ("src/{net,runtime}/**", "src/core/x.cs", False),
    ("*.{asmdef,csproj}", "game/Game.asmdef", True),
    ("Directory.Build.*", "Directory.Build.props", True),
    ("src\\win\\**", "src/win/a.py", True),
])
def test_match(pattern, path, expected):
    assert match(pattern, path) is expected


def test_match_any_returns_first_hit():
    assert match_any(["docs/**", "*.md"], "docs/a.md") == "docs/**"
    assert match_any(["src/**"], "docs/a.md") is None


def test_static_prefix():
    assert static_prefix("src/net/**") == ["src", "net"]
    assert static_prefix("src/*/x") == ["src"]
    assert static_prefix("*.md") is None


@pytest.mark.parametrize("a,b,expected", [
    ("src/net/**", "src/net/codec.cs", True),
    ("src/net/**", "src/ui/**", False),
    ("src/**", "src/net/**", True),
    ("docs/a.md", "docs/b.md", False),
    ("docs/a.md", "docs/a.md", True),
    ("*.md", "src/**", True),        # unanchored: assume it can overlap
    ("src/a.cs", "src/*.cs", True),
    ("server/**", "client/**", False),
])
def test_may_overlap(a, b, expected):
    assert may_overlap(a, b) is expected
    assert may_overlap(b, a) is expected
