# Writing a validation contract

A contract assertion is a statement a reviewer can check without trusting the worker:

- **Good**: "A1: `foreman tier app --paths docs/x.md` prints `app: lint`." "A2: a save while the lease is held by
  another zone is refused with 409 and writes nothing (test `SaveRefusedWithoutLease`)."
- **Bad**: "The tier code is correct." "Saves are safe." (no check, or the check is the worker's own judgement)

Rules:
- Write assertions from the goal and the user-visible behaviour, before the tasks. Writing them after shapes them
  to the implementation, and then they prove nothing.
- Each assertion names how it is checked: a command and its expected result, a test by name, or a behaviour
  observed in a named way (a screenshot, a log line).
- Name the tier that must run. A change that touches an escalation path needs `full` before merge.
- Never weaken an assertion, a test, a threshold or a gate to make a task pass. If one is wrong, that is a
  decision for the owner, recorded in the plan's Decision log.
- Keep the list short. Five sharp assertions beat twenty vague ones; each costs reviewer time.

Factory's measured result: validation took 37% of a long mission and produced 34% more working features. Most
multi-agent failures are verification failures (MAST: ~23%), so the contract is where the time goes.
