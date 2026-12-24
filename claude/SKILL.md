---
name: agentops
description: >
  Hand coding work to AgentOps: cheaper workers write the code in a git worktree, a reviewer and the safety gate
  check it, and nothing is merged for you. Use when the user wants a change built by AgentOps, asks to "hand off",
  "queue" or "write a task" for it, or when a plan is agreed and the coding should not happen in this session.
---
# Handing work to AgentOps

AgentOps is installed in {HERE}. You plan and review; its workers write the code.

1. Agree the design with the user first. Do not write the product code yourself.
2. Write one task file per independent piece in the target repository's `tasks/` folder (or the folder `repos:` in
   `~/.agentops/config.yaml` names for it), as `tasks/<name>.md`:

```
---
title: What this task delivers
allowed: src/feature/*, tests/test_feature.py     # globs the worker may change
checks: python -m pytest -q tests/test_feature.py  # commands separated by " | "; must pass
tier: cheap
status: todo
from: <this session's id>
after: <earlier task name>                         # only when it needs that task done first
---
Instructions, interfaces and acceptance tests for the worker.
```

   `forbidden:` (globs), `base:` (a branch to start from) and `skills:` are optional.
3. Do not run `loop.py` yourself. The watcher picks `status: todo` files up and writes `done` or `blocked` back:
   `python "{HERE}/loop.py" --watch` (check it is running; start it if not).
4. A blocked task has `QUESTION:` lines in its report under `{HERE}/logs/`. The user answers them on the dashboard
   (`python "{HERE}/dashboard.py"`, http://127.0.0.1:8777). Say plainly what passed and what is blocked.

Never merge or approve a pull request, and never put passwords, keys or tokens in a task file.
