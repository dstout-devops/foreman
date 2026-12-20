---
name: onboard
description: Add a repo to a foreman workspace - derive a draft tier map, caps, resources and permissions from the repo's own checks, confirm with the owner, write repos/<name>.toml. Use when the owner wants foreman to coordinate a new repo.
---
# Onboard a repo

1. **Read the repo's own truth**, never guess: its CLAUDE.md / AGENTS.md, CI workflows, the check and test scripts
   and what paths each covers, build files, and anything that is exclusive (one GUI editor, one device, one
   database). The repo's checks are the oracle; the tier map only chooses among them.
2. **Draft** `repos/<name>.toml` from `references/repo-template.toml`:
   - `remote`, not `path`: the file is shared, a path is one machine's. If the checkout you read is not at the
     default place, name it in `.foreman/local.toml` (`[repos.<name>] path`), which is gitignored.
   - `tiers.rules`: ordered globs, specific before general, to `lint` (docs, prose, config that no check reads),
     `fast` (the repo's quick check), `seam` (paths whose breakage only a slower suite catches: protocols, schemas,
     persistence, shared runtime). Point each tier at the repo's real commands.
   - `escalate`: build and CI config, dependency manifests and locks, the check scripts themselves: anything that
     changes what the checks mean forces `full`.
   - `unknown = "fast"` or higher; never `lint`.
   - `max_writers` (start at 1-2), `uses_resources` for exclusive tools, `landing`, and the commands workers must
     not run (the expensive tiers) in `[permissions] deny_commands`.
3. **Prove it on history**: `foreman tier <name> <sha>~1..<sha>` for ten recent commits of different kinds. Every
   result must look right to someone who knows the repo; fix the map until it does.
4. **Ask the owner**, as questions with your recommendation and pros and cons: the caps, the landing mode, which
   checks are too expensive for workers, and any path whose tier you are unsure of.
5. `foreman sync <name>`, `foreman doctor`, `foreman lint`, then `foreman commit -m "onboard <name>"`. A tier map the repo should own can
   move to the repo as `.foreman/repo.toml` (it then wins for tiers, escalate and full) through that repo's review.
