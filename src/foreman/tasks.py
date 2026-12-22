"""Task files: `+++` TOML frontmatter, then Markdown sections (## Brief, ## Validation, ## Report, ## Landed
meanwhile). One file per task; only the coordinator or the reconciler writes the frontmatter, only the task's own
worker writes its Report."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FENCE = "+++"
STATUSES = ("draft", "ready", "claimed", "working", "review", "landing", "done", "blocked", "dropped")
WRITING = ("claimed", "working")                     # count against a repo's max_writers and its resources
IN_FLIGHT = ("claimed", "working", "review", "landing")  # their branches are unmerged: writes must not overlap
OPEN = ("draft", "ready") + IN_FLIGHT + ("blocked",)
SECTIONS = ("Brief", "Validation", "Report", "Landed meanwhile")
KEY_ORDER = ("id", "title", "repo", "status", "tier", "profile", "writer", "session", "started", "lease_until", "branch",
             "worktree", "model", "effort", "claude_version", "reviews",
             "verified_commit", "verified_command", "verified_exit", "verified_seconds", "verified_at", "pr", "writes", "reads", "depends_on", "plan", "blocked_on", "created", "updated")


class TaskFormatError(Exception):
    pass


@dataclass
class Task:
    path: Path
    meta: dict
    body: str
    sections: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.meta.get("id", "")

    @property
    def status(self) -> str:
        return self.meta.get("status", "")

    @property
    def repo(self) -> str:
        return self.meta.get("repo", "")

    @property
    def writes(self) -> list[str]:
        return self.meta.get("writes", [])


def parse_text(text: str, path: Path) -> Task:
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    if not lines or lines[0].strip() != FENCE:
        raise TaskFormatError(f"{path.name}: must start with a '+++' line")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == FENCE)
    except StopIteration:
        raise TaskFormatError(f"{path.name}: frontmatter has no closing '+++'") from None
    try:
        meta = tomllib.loads("\n".join(lines[1:end]))
    except tomllib.TOMLDecodeError as e:
        raise TaskFormatError(f"{path.name}: frontmatter is not valid TOML: {e}") from None
    body = "\n".join(lines[end + 1:])
    return Task(path=path, meta=meta, body=body, sections=split_sections(body))


def parse(path: Path) -> Task:
    return parse_text(path.read_text(encoding="utf-8"), path)


def split_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in body.split("\n"):
        m = re.match(r"^## (.+?)\s*$", line)
        if m:
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current, buf = m.group(1), []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return sections


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"unsupported frontmatter value {value!r}")


def dump_meta(meta: dict) -> str:
    keys = [k for k in KEY_ORDER if k in meta] + sorted(k for k in meta if k not in KEY_ORDER)
    return "\n".join(f"{k} = {_toml_value(meta[k])}" for k in keys)


def render(task: Task) -> str:
    body = task.body if task.body.startswith("\n") else "\n" + task.body
    return f"{FENCE}\n{dump_meta(task.meta)}\n{FENCE}{body}"


def write(task: Task) -> None:
    task.path.write_text(render(task), encoding="utf-8", newline="\n")


def load_all(tasks_dir: Path) -> tuple[list[Task], list[str]]:
    tasks: list[Task] = []
    problems: list[str] = []
    for path in sorted(tasks_dir.glob("*.md")):
        try:
            tasks.append(parse(path))
        except TaskFormatError as e:
            problems.append(str(e))
    return tasks, problems


def set_section(task: Task, name: str, text: str) -> None:
    """Replace the body of `## <name>` (adding the section at the end if missing)."""
    body = task.body.replace("\r\n", "\n")
    head = f"\n## {name}\n"
    if head not in body:
        body = body.rstrip("\n") + "\n" + head
    start = body.index(head) + len(head)
    nxt = body.find("\n## ", start - 1)
    end = len(body) if nxt < 0 else nxt
    rest = ("\n" + body[end + 1:]) if nxt >= 0 else ""
    task.body = body[:start] + text.strip("\n") + "\n" + rest
    task.sections = split_sections(task.body)
