# Evaluating the reviewer

`cases/` holds 31 small changes: 22 with one known defect, 9 clean ones that must pass. The tests of every case pass,
so only a review tells them apart (`tests/test_evals.py` checks that, for free). `run.py` gives them to one or more
reviewers and counts the defects caught and the clean changes refused. Its docstring says how to use it.

```
git show main:plugin/agents/reviewer.md > old.md
python evals/reviewer/run.py --arm old.md --arm plugin/agents/reviewer.md --runs 2 --jobs 8 --max-usd 12 --out runs.jsonl
```

Each run is a paid `claude` session. This is a script of its own because `claude plugin eval` cannot start a named
agent, compare two versions of one, or grade with code.

## Results
2026-12-22, Claude Code 2.1.354, the model named in the agent file, each arm once over 21 cases and twice over the 10
harder ones:

| Reviewer | Caught | Clean refused | Clean answers with a minor finding | A run |
|---|---|---|---|---|
| before 0.2.1 (Bash, "80% confident"), effort high | 29/29 | 0/12 | 0/12 | $0.05, 10 s |
| 0.2.1 (packet, no Bash, reports everything), effort high | 29/29 | 0/12 | 6/12 | $0.07, 14 s |
| 0.2.1, effort medium | 29/29 | 0/12 | 6/12 | $0.07, 12 s |

What this shows: taking Bash away and lifting the confidence filter lost nothing and refused nothing it should not, and
the new prompt does report what the old one kept to itself. What it does not show: that the new one catches more, or
that `medium` is enough. Every arm caught everything, so these cases are too easy to rank reviewers. When a review
misses a real defect, add it here as a case, reduced to a few files that name no project.
