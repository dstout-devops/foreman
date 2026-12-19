"""Path globs, gitignore-style, over repo-relative POSIX paths.

- A pattern with a "/" (other than a trailing one) is anchored at the repo root: "docs/**", "src/*.cs".
- A pattern without one matches the basename at any depth: "*.md", "*.asmdef".
- "**" matches any number of path segments, including none; "*" and "?" stay within one segment.
- A trailing "/" means the directory and everything under it.
- "{a,b}" alternatives are expanded (not nested).
"""
from __future__ import annotations

import re
from functools import lru_cache

_WILD = set("*?[{")


def _expand_braces(pattern: str) -> list[str]:
    start = pattern.find("{")
    if start < 0:
        return [pattern]
    end = pattern.find("}", start)
    if end < 0:
        return [pattern]
    head, body, tail = pattern[:start], pattern[start + 1:end], pattern[end + 1:]
    out: list[str] = []
    for alt in body.split(","):
        out.extend(_expand_braces(head + alt + tail))
    return out


def _translate(pattern: str) -> str:
    p = pattern.replace("\\", "/")
    anchored = "/" in p.rstrip("/")
    p = p.lstrip("/")
    if p.endswith("/"):
        p += "**"
    out: list[str] = []
    i = 0
    while i < len(p):
        c = p[i]
        if c == "*":
            if p.startswith("**", i):
                j = i + 2
                if j < len(p) and p[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                out.append(".*")
                i = j
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    body = "".join(out)
    return ("^" if anchored else "^(?:.*/)?") + body + "$"


@lru_cache(maxsize=4096)
def compile_glob(pattern: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{_translate(p)})" for p in _expand_braces(pattern)))


def match(pattern: str, path: str) -> bool:
    return compile_glob(pattern).match(path.replace("\\", "/")) is not None


def match_any(patterns, path: str) -> str | None:
    """The first pattern that matches, or None."""
    for pattern in patterns:
        if match(pattern, path):
            return pattern
    return None


def static_prefix(pattern: str) -> list[str] | None:
    """The literal leading segments of an anchored pattern; None if it can match anywhere (unanchored)."""
    p = pattern.replace("\\", "/")
    if "/" not in p.rstrip("/"):
        return None
    segments: list[str] = []
    for seg in p.strip("/").split("/"):
        if any(ch in _WILD for ch in seg):
            break
        segments.append(seg)
    return segments


def _is_literal(pattern: str) -> bool:
    return not any(ch in _WILD for ch in pattern)


def may_overlap(a: str, b: str) -> bool:
    """Conservative: True unless the two globs provably match disjoint path sets."""
    if _is_literal(a) and match(b, a.rstrip("/")):
        return True
    if _is_literal(b) and match(a, b.rstrip("/")):
        return True
    pa, pb = static_prefix(a), static_prefix(b)
    if pa is None or pb is None:
        return True
    n = min(len(pa), len(pb))
    if pa[:n] != pb[:n]:
        return False
    # Same leading directories. Two fully literal paths overlap only if one is the other or under it.
    if _is_literal(a) and _is_literal(b):
        return True if len(pa) != len(pb) else pa == pb
    return True
