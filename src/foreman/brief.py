"""The coordinator's brief: what a fresh (or just-compacted) coordinator session needs, rebuilt from disk.

Constraints first (they are what compaction loses most), then the board's open work, then the last handoff, then
the active plans. Capped at `brief.max_chars` so it stays a small, stable prefix.
"""
from __future__ import annotations

import re

from .config import Workspace
from .ledger import Finding
from .tasks import IN_FLIGHT, Task

DEFAULT_MAX = 8000


def _read(path) -> str:
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def _title(path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^#\s+(.+)", line)
        if m:
            return m.group(1).strip()
    return path.stem


def _line(t: Task) -> str:
    m = t.meta
    bits = [f"{t.id} [{t.status}] {m.get('repo', '?')}: {m.get('title', '')}"]
    if m.get("writer"):
        bits.append(f"writer {m['writer']}")
    if m.get("branch"):
        bits.append(f"branch {m['branch']}")
    if t.status == "blocked" and m.get("blocked_on"):
        bits.append(f"blocked on {m['blocked_on']}")
    return "- " + "; ".join(bits)


def build(ws: Workspace, tasks: list[Task], findings: list[Finding]) -> str:
    parts = [f"# foreman brief: workspace {ws.name} ({ws.root})", ""]
    constraints = _read(ws.ledger_path("constraints"))
    if constraints:
        parts += ["## Constraints (always in force)", constraints, ""]

    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    summary = ", ".join(f"{s} {n}" for s, n in sorted(counts.items())) or "no tasks"
    parts += ["## Board", summary]
    attention = [t for t in tasks if t.status == "blocked" or t.status in IN_FLIGHT]
    parts += [_line(t) for t in sorted(attention, key=lambda t: (t.status, t.id))]
    ready = [t for t in tasks if t.status == "ready"]
    if ready:
        parts.append(f"- ready to dispatch: {', '.join(t.id for t in ready)}")
    errors = [f for f in findings if f.level == "error"]
    if errors:
        parts.append(f"- ledger has {len(errors)} lint errors: run `foreman lint`")
    parts.append("")

    handoff = _read(ws.ledger_path("handoff"))
    if handoff:
        parts += ["## Last handoff", handoff, ""]

    active = ws.ledger_path("plans") / "active"
    plans = sorted(active.glob("*.md")) if active.is_dir() else []
    if plans:
        parts += ["## Active plans"] + [f"- {p.relative_to(ws.root).as_posix()}: {_title(p)}" for p in plans] + [""]

    parts.append("Full board: `foreman board`; a task: its file under board/tasks/. State lives on disk: write "
                 "decisions and status there before relying on them.")
    text = "\n".join(parts).strip() + "\n"
    limit = ws.data.get("brief", {}).get("max_chars", DEFAULT_MAX)
    if len(text) > limit:
        note = "\n…(brief truncated: read the files above directly)\n"
        text = text[: limit - len(note)].rstrip() + note
    return text
