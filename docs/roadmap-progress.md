# Production roadmap: progress

For the next session. The step names (1A, 3C, ...) are those of the implementation checklist in `docs/production-roadmap.md`, which
may not be committed. Done so far: the seven safety fixes, one commit each, on branch `safety-fixes`, not merged or pushed.

| Step | State | What was done, and what is left |
|---|---|---|
| 1A Copilot check sees every model | done | `config.reachable`; `doctor --copilot` names project, setting and model |
| 1B Keep to the chosen provider | done | `providers:` in the settings, checked again in `run_worker.run_model`, `loop.read_model` and `loop.opencode_verdict` |
| 3A Start from the right commit | part | Tasks start from your own main when it is ahead of `origin`. Left: planning on the same commit, uncommitted changes, a first commit |
| 3B Start only what was approved | part | Start takes one task, or a folder with a `PLAN.md`. Left: the goal box on the dashboard, approval again after a change |
| 3C Trust only checked results | done | The first reviewer only reads and must answer with a review; files are looked at again right before the commit |
| 4A Stop for good | part | Stop ends the whole task and writes `cancelled` into its file. Left: a record of each step, for interruptions in the middle of a commit or push |
| 4C No secrets in reports | part | `gate.redact` for reports, notes, new logs, pull request texts and the diagnosis. Left: old logs, backup and going back a version |
| 1C, 1D, 2A, 3D, 4B | to do | |
| 2B, 2C, 5A | on hold | Only useful once other people install AgentOps |

Decided on the way:

- Projects that were added keep the handoff they have: a session writes a `todo` task file and the watcher starts it.
- No database for running tasks: the task file is the record.
- The setup page and `init` do not ask about `providers` for the mixed OpenRouter setup, which needs two.

Checked at the end of this round: all 733 tests on Windows with Python 3.13, `ruff`, and the dashboard in a
browser. On Python 3.11 the code only compiled here; GitHub runs the tests there. No paid model
was called, so the read-only first review has not run against a real provider yet: watch the first one.

Next: 1C (OpenRouter on its own) and 1D (what is missing, said in one place), then 2A.
