# How AgentOps works

Two pictures: what happens to **one task** in the loop, and how **one session** runs **several tasks**.
Commands and settings are in the [README](../README.md).

## 1. One task through the loop (`loop.py`)

You (or a Claude Code / OpenCode session) write a task file: `tasks/<project>/<name>.md` with `title`, `allowed`
(files the worker may change), `checks` (commands that must pass) and `tier`. Then:

```mermaid
flowchart TD
    T["Task file<br/>tasks/&lt;project&gt;/&lt;name&gt;.md"] --> F["Fetch origin<br/>(skipped with no remote; starts from --base<br/>or the checked-out branch)"]
    F --> W["New worktree<br/>branch factory/&lt;name&gt; from the base branch"]
    W --> C1["Worker codes<br/>run_worker.py: cheap model via OpenCode,<br/>fallback chain from models.json"]
    C1 -- failed --> C2["Worker retries once<br/>with the failure as notes"]
    C2 -- failed --> B(["BLOCKED at worker, review, gate, finish or verdict<br/>report in logs/loop-*.md"])
    C1 -- ok --> R
    C2 -- ok --> R["Intermediate review<br/>review.py: cheap model reads the diff"]
    R -- findings --> FX["One fix round<br/>worker gets the findings as notes"]
    FX -- failed --> B
    R -- NO FINDINGS --> G
    FX -- ok --> G["Gate<br/>gate.py: only allowed files changed,<br/>no secrets, nothing committed by the worker"]
    G -- fails --> B
    G -- ok --> FN["Finish<br/>finish.py: checks run again, commit on the branch"]
    FN -- fails --> B
    FN -- ok --> V["Final review<br/>Claude (or OpenCode) reads task + diff,<br/>must answer VERDICT: PASS"]
    V -- not PASS --> B
    V -- PASS --> RD(["READY<br/>branch marked ready"])
    B --> U["Frontier model diagnoses<br/>(max 2, sonnet via roles.final)"]
    U -- "retry with notes" --> C1
    U -- give up --> NY(["NEEDS YOU<br/>reason: needs you: ...<br/>QUESTION in the loop report"])
    RD --> PR{"pull_requests setting"}
    PR -- ask --> P1["You run open_pr.py"]
    PR -- auto --> P2["Branch pushed, PR opened"]
    P1 --> M["You review and merge<br/>(AgentOps never merges)"]
    P2 --> M
```

What each step guards against:

| Step | Who | Stops |
|---|---|---|
| Worker | cheap model, sandboxed (`templates/opencode.json`) | no web, no git commit/push, no paths outside the worktree |
| Intermediate review | cheap model | obvious bugs, before Claude spends anything |
| Gate | code, no model | files outside `allowed`, credentials, a worker sneaking in a commit |
| Finish | code | checks that fail on the final state |
| Final review | Claude (Opus by default) | a change that does not do what the task says |

Every model call is recorded with its role and its tokens in `logs/usage.jsonl`; the dashboard's Usage panel and
`python usage.py` total them per role and model, with what was paid and the list-price estimate.

Every step writes to `logs/`; the dashboard (`python dashboard.py`, http://127.0.0.1:8777) reads those files.

## 2. One session, several tasks

A session is the planner: it talks with you, writes the task files, and hands them to AgentOps. AgentOps does the
coding in separate worktrees, so tasks that touch different files run at the same time.

```mermaid
flowchart LR
    U(["You<br/>(typed or voice)"]) --> S["Session<br/>Claude Code or OpenCode:<br/>plans, writes task files"]
    S --> T1["task A.md"]
    S --> T2["task B.md"]
    S --> T3["task C.md<br/>(needs A first)"]

    subgraph Q["Task files<br/>(status: todo, from: session id)"]
        T1 --> Q1["A<br/>status: todo"]
        T2 --> Q2["B<br/>status: todo"]
        T3 --> Q3["C<br/>status: todo<br/>after: A"]
    end

    Q1 --> W["loop.py --watch<br/>scans tasks/ every 30s"]
    Q2 --> W
    Q3 --> W

    W --> L1["loop.py A<br/>worktree factory/A"]
    W --> L2["loop.py B<br/>worktree factory/B"]
    W -. "start after A is done" .-> L3["loop.py C<br/>worktree factory/C"]

    L1 --> D["Dashboard<br/>one line per session,<br/>a lane per worktree"]
    L2 --> D
    L3 --> D
    D --> U
    L1 --> RA(["A ready -> PR"])
    L2 --> RB(["B ready -> PR"])
```

How the pieces stay connected:

- **Session ID.** Each run records the ID of the session that asked for it (`AGENTOPS_SESSION_ID`, else the Claude
  Code or OpenCode session's own ID). The dashboard files the run under that session, so all of a session's tasks
  appear on its line, one lane per worktree.
- **Independent tasks run in parallel.** Each gets its own worktree and branch, so they cannot overwrite each other.
  Give tasks that touch the same files an order instead (C after A above).
- **Dependent tasks wait.** Give the later task an `after: <earlier task>` line: the watcher starts it only once that
  file says `done`. Every worktree still starts from the base branch, so merge the earlier branch before the later
  task needs its changes.
- **You stay in control from the dashboard.** Today: Stop and Re-run. Coming with `tasks/agentops/dashboard-controls.md`:
  Start / Cancel a queued task, Open PR, Send fix notes, New task form.

## Today vs. after task-file pickup and the dashboard controls

| | Today | After `task-pickup` + `dashboard-controls` |
|---|---|---|
| Hand a task over | session runs `loop.py` itself | session writes the task file with `status: todo`; `python loop.py --watch` starts it |
| Repo with no remote | loop fails at `git fetch origin` | loop uses `--base` or the checked-out branch |
| Investigation runs | session ID often blank | `taskfile.session_id()` records the asking session |
| Start, cancel, open PR, fix notes | terminal | dashboard buttons (each asks first; nothing merges) |
