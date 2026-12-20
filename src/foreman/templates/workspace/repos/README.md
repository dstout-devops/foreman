# repos/

One TOML file per coordinated repo; the file name is the repo's name in tasks (`repo = "<name>"`). Keys are in the
engine's docs/config.md. A repo is named by its `remote`; `foreman sync` clones it to `.foreman/repos/<name>` unless
this machine's `.foreman/local.toml` (gitignored) says where a checkout already is. A minimal example:

```toml
remote = "https://github.com/me/my-service.git"
default_branch = "main"
max_writers = 2
profile = "worker-default"

escalate = [".github/**", "*.lock"]   # always full before merge

[tiers]
unknown = "fast"
rules = [
  { glob = "docs/**", tier = "lint" },
  { glob = "*.md", tier = "lint" },
  { glob = "src/api/**", tier = "seam" },
  { glob = "src/**", tier = "fast" },
]

[tiers.commands]
lint = "make lint"
fast = "make test"
seam = "make test-integration"
full = "make test-all"

[full]
command = "make test-all"
checkout = "C:/git/my-service-main"
```

Rules are first-match-wins, so put specific globs before general ones.
