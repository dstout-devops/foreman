# foreman (engine)

The engine of foreman: a Python CLI plus a Claude Code plugin that coordinate worker sessions across repos from a
workspace of configuration and an on-disk ledger. Read [docs/architecture.md](docs/architecture.md) before changing
the design; [docs/research.md](docs/research.md) holds the evidence behind it.

## Rules
- **The engine names no project.** No repo, language, tool or path of any project in code, schemas, templates or
  docs examples beyond generic ones (`make test`, `src/**`). Anything specific is workspace configuration. The test
  `test_second_unrelated_workspace` is the guard: a different kind of workspace must work with no engine change.
- **State lives on disk.** A command that changes state writes it to the ledger; no command keeps state in memory
  between runs. The board depends only on the ledger, never on the clock.
- **Stdlib only in the core** (Python 3.11: `tomllib`, `argparse`). Optional features go behind extras (`[sdk]`).
- **Unknown keys are errors.** Every config and frontmatter key is in a schema under `src/foreman/schemas/`; a new
  key gets a schema entry, a row in [docs/config.md](docs/config.md), and a test.
- **Conservative by default.** When unsure, overlap checks report a clash, the tier selector picks a higher tier, and
  permissions keep the deny.
- **Plugin hooks run in every session** (user scope): each must exit 0 at once outside a workspace or worker, read
  the hook input's `cwd` (never `CLAUDE_PROJECT_DIR`), and stay fast.
- **Portable**: `pathlib`, forward-slash globs, no shell-specific code; Windows is the primary platform.
- Re-check the harness when the model generation changes; delete what no longer earns its place.

## Commands
| Task | Command |
|---|---|
| Tests | `python -m pytest -q` |
| Validate the plugin | `claude plugin validate plugin` |
| Run the CLI from source | `python -m foreman.cli ...` with `PYTHONPATH=src`, or `pip install -e .` |
| After changing the reviewer agent (paid runs, see [evals](evals/reviewer/README.md)) | `python evals/reviewer/run.py --arm <old> --arm <new> --max-usd <n> --out <file>` |
| Try a throwaway workspace | `foreman init <scratch dir> --name demo` |

## Versioning
Semver in `src/foreman/__init__.py`, `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and
`.claude-plugin/marketplace.json`, all equal (`claude plugin tag` checks the plugin pair). A breaking change to a
config or frontmatter key bumps the minor version while 0.x.
