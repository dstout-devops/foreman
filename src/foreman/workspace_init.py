"""`foreman init`: create a workspace from the engine's templates."""
from __future__ import annotations

import subprocess
from importlib.resources import as_file, files
from pathlib import Path

from . import __version__

# Template files whose names cannot ship as-is in a package (dotfiles, empty-folder markers).
RENAMES = {"_gitignore": ".gitignore", "_gitkeep": ".gitkeep", "_gitattributes": ".gitattributes"}


def default_engine_spec() -> str:
    major, minor, *_ = (int(x) for x in __version__.split("."))
    return f">={major}.{minor},<{major}.{minor + 1}" if major == 0 else f">={major}.{minor},<{major + 1}"


def init(target: Path, name: str, git: bool = True) -> list[Path]:
    target = target.resolve()
    if (target / "workspace.toml").exists():
        raise FileExistsError(f"{target} is already a workspace")
    created: list[Path] = []
    subs = {"{{name}}": name, "{{engine}}": default_engine_spec()}
    with as_file(files("foreman").joinpath("templates", "workspace")) as src:
        for path in sorted(Path(src).rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(src)
            dest = target / rel.parent / RENAMES.get(rel.name, rel.name)
            if dest.exists():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = path.read_text(encoding="utf-8")
            for key, value in subs.items():
                text = text.replace(key, value)
            dest.write_text(text, encoding="utf-8", newline="\n")
            created.append(dest)
    if git and not (target / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main", str(target)], check=True)
    return created
