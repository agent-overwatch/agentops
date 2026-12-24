# How AgentOps works

Two pictures: what happens to **one task** in the loop, and how **one session** runs **several tasks**.
Commands and settings are in the [README](../README.md).

## 1. One task through the loop (`loop.py`)

You, a session or the planner writes a task file, `tasks/<name>.md`, with `title`, `allowed`
(files the worker may change), `checks` (commands that must pass) and `tier`. Then:

```mermaid
flowchart TD
    T["Task file"] --> W["New worktree, branch factory/&lt;name&gt;<br/>from the base branch, plus the code of the<br/>tasks it comes after"]
    W --> C["Worker<br/>run_worker.py: the tier's models in order,<br/>on OpenCode, Claude Code or Codex"]
    C -- "failed: once more, a tier up" --> C
    C -- ok --> R["Intermediate review<br/>review.py, and reviewers of your own"]
    R -- findings --> FX["Worker fixes them"]
    R -- NO FINDINGS --> G
    FX --> G["Gate<br/>gate.py: only allowed files changed, no secrets,<br/>nothing committed by the worker, checks pass"]
    G -- ok --> FN["Finish<br/>finish.py: checks run again, commit on the branch"]
    FN -- ok --> V["Final review<br/>reads task + diff, must answer VERDICT: PASS"]
    G -- problem --> L["Worker fixes it, a tier up after the first time<br/>(limits.fix_rounds, 2 by default)"]
    FN -- problem --> L
    V -- FAIL --> L
    L --> G
    V -- PASS --> RD(["READY<br/>branch marked ready"])
    C -- "still failed" --> B(["BLOCKED<br/>report in logs/loop-*.md"])
    L -- "rounds used up" --> B
    V -- "a QUESTION for you" --> B
    B --> U["A stronger model diagnoses<br/>(started by the watcher, at most 2 times)"]
    U -- "retry with notes" --> C
    U -- give up --> NY(["NEEDS YOU<br/>your answer on the dashboard continues it"])
    RD --> PR{"pull_requests setting"}
    PR -- ask --> P1["You run open_pr.py"]
    PR -- auto --> P2["Branch pushed, PR opened"]
    P1 --> M["You review and merge<br/>(AgentOps never merges to your base branch)"]
    P2 --> M
```

What each step guards against:

| Step | Who | Stops |
|---|---|---|
| Worker | cheap model, limited by `harness.py` and `templates/opencode.json` | no web, no git commit/push, no paths outside the worktree |
| Intermediate review | cheap model | obvious bugs, before the expensive model spends anything |
| Gate | code, no model | files outside `allowed`, credentials, a worker sneaking in a commit |
| Finish | code | checks that fail on the final state |
| Final review | `roles.final` (Claude Opus by default) | a change that does not do what the task says |

Every model call is recorded with its role and its tokens in `logs/usage.jsonl`; the dashboard's Usage panel and
`python usage.py` total them per role, model, session, task or plan, with what was paid and the list-price estimate.

Every step writes to `logs/`; the dashboard (`python dashboard.py`, http://127.0.0.1:8777) reads those files.

## 2. One goal, several tasks

One task is the normal answer. `plan.py` (or the session you talk to) splits a goal only when that pays:

| The work | What happens |
|---|---|
| Coding pieces with separate files and a check each | side by side, then a `join` task merges and tests them |
| Coding pieces that need the same file | one task, or in order with `after` |
| Independent questions (one per system, log or theory) | side by side, then one task combines the answers |
| Cause not known yet | investigate first; the coding task that comes `after` gets the findings |

```mermaid
flowchart LR
    U(["Your goal"]) --> P["plan.py<br/>reads a copy of the project"]
    P --> PL["PLAN.md and task files<br/>status: planned"]
    PL -- "you start it" --> W["loop.py --watch"]
    W --> A["api<br/>worktree factory/x-api"]
    W --> B["page<br/>worktree factory/x-page"]
    A --> J["join<br/>merges both branches, runs all checks,<br/>a worker settles conflicts"]
    B --> J
    J --> V["Final review of the whole change"]
    V --> RD(["one branch, one pull request"])
```

```mermaid
flowchart LR
    U(["Why is checkout slow?"]) --> P["plan.py"]
    P --> Q1["database<br/>(MCP tools, read-only)"]
    P --> Q2["web server logs<br/>(MCP tools, read-only)"]
    P --> Q3["recent code changes"]
    Q1 --> AN["answer<br/>one combined finding"]
    Q2 --> AN
    Q3 --> AN
    AN --> D(["report in logs/findings-*.md,<br/>or a coding task that starts from it"])
```

AgentOps checks a plan before writing it: at most 8 tasks, no circles, a check for every coding task, and no two tasks
side by side that may change the same files. The planner gets one more try when something is wrong.

How the pieces stay connected:

- **Session ID.** Each run records the ID of the session that asked for it (`AGENTOPS_SESSION_ID`, else the Claude
  Code or OpenCode session's own ID). The dashboard files the run under that session, one lane per worktree.
- **`after:`** The watcher starts a task once every task it names says `done`. A coding task then starts with their code
  already merged into its branch, and any task gets what the questions among them found, as information.
- **Overlap.** The watcher does not run two coding tasks at once in one repository when their `allowed` lists may meet.
  The later one waits, and says so in its `reason`.
- **Limits.** `--max 2` coding tasks and `--max-reading 4` questions at once. With `limits.stop_at_budget: true` nothing
  new starts once the day's OpenRouter budget is spent.
- **Retry.** A task set back to `todo` goes on in its own worktree, with why it stopped as notes.
- **You stay in control.** The dashboard starts a plan, cancels, retries, answers questions, opens pull requests.
