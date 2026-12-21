"""foreman's plugin hook entry point: `python run.py <event>`, hook input on stdin.

Runs in every Claude Code session (user scope), so it must be quick and silent outside foreman: the real work is in
the `foreman` package (foreman.hooks), which decides from the hook input's cwd whether this session is foreman's.
"""
import sys
from pathlib import Path

try:
    from foreman.hooks import main
except ImportError:
    # A development checkout: plugin/ sits beside src/.
    src = Path(__file__).resolve().parents[2] / "src"
    if (src / "foreman").is_dir():
        sys.path.insert(0, str(src))
        from foreman.hooks import main
    else:
        # Not installed. Say so only where it matters: inside a workspace.
        import json
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        try:
            cwd = Path(json.loads(raw).get("cwd") or ".")
        except (ValueError, AttributeError):
            cwd = Path.cwd()
        if any((d / "workspace.toml").is_file() for d in (cwd.resolve(), *cwd.resolve().parents)):
            print("foreman plugin: the foreman CLI is not installed for this Python "
                  "(python -m pip install -e <foreman checkout>); hooks are off.", file=sys.stderr)
        sys.exit(0)

sys.exit(main())
