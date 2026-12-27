---
name: agentops
description: >
  Hand coding work to AgentOps: cheaper workers write the code in a git worktree, a reviewer and the safety gate
  check it, and nothing is merged for you. Use when the user wants a change built by AgentOps, asks to "hand off",
  "queue" or "write a task" for it, when a plan is agreed and the coding should not happen in this session, or when
  several investigations can run side by side.
---
# Handing work to AgentOps

AgentOps is installed in {HERE}. You plan and review; its workers write the code.

1. Agree the design with the user first. Do not write the product code yourself.
2. Decide how many tasks it takes. **One is the normal answer.** Use several only when the work splits:
   - Coding: two or more pieces that change different files and each have a check of their own. Pieces that need the same
     file are one task, or run in order with `after`. Pieces side by side need a last task of `type: join`.
   - Investigation (`type: investigation`): independent questions, one per system, log or theory, run side by side, as
     they only read. Add one more that comes `after` them and combines the answers.
   - The cause is not known yet: investigate first. A coding task `after` an investigation gets what it found.
   `python "{HERE}/plan.py" --repo <repo> --goal-file <file>` can make the plan for you: it writes `PLAN.md` and the task
   files, checks that no two overlap, and starts nothing until you run it with `--start <name>`. Show the user the plan first.
3. Write one task file per piece in the target repository's `tasks/` folder, or the one `python "{HERE}/ask.py" --list` shows for
   it, as `<name>.md`. Never open `~/.agentops/config.yaml` for this: it can hold tokens.

```
---
title: What this task delivers
allowed: src/feature/*, tests/test_feature.py     # globs the worker may change
checks: python -m pytest -q tests/test_feature.py  # commands separated by " | "; must pass
tier: cheap
status: todo
from: <this session's id>
after: <earlier task name>                         # only when it needs that task: it starts with its code or findings
---
Instructions, interfaces and acceptance tests for the worker.
```

   `type:` (`development` when left out; `join`; or a question type, which needs no `allowed`), `forbidden:` (globs),
   `base:` (a branch to start from) and `skills:` are optional.
4. Do not run `loop.py` yourself. The watcher picks `status: todo` files up and writes `done` or `blocked` back:
   `python "{HERE}/loop.py" --watch` (check it is running; start it if not).
5. A blocked task has `QUESTION:` lines in its report under `{HERE}/logs/`. The user answers them on the dashboard
   (`python "{HERE}/dashboard.py"`, http://127.0.0.1:8777). Say plainly what passed and what is blocked.

Never merge or approve a pull request, and never put passwords, keys or tokens in a task file.
