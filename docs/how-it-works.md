# How AgentOps works

The pictures: how the **parts** connect, what happens to **one task** in the loop, and how **one goal** becomes
**several tasks**. Commands are in the [README](../README.md), settings in [Configuration](configuration.md).

## 1. The parts

```mermaid
flowchart TD
    Y(["You, in a Claude Code or OpenCode session<br/>(agentops skill or agent), or a terminal"])
    CF[("Settings<br/>~/.agentops/config.yaml")]
    subgraph AO["AgentOps, on your computer"]
        P["Planner<br/>plan.py"]
        TF[("Task files<br/>tasks/*.md in your repository")]
        W["Watcher<br/>loop.py --watch"]
        LO["Coding loop, one per task<br/>loop.py: worker, reviews,<br/>gate, final review"]
        AS["Questions<br/>ask.py: answer, review"]
        H["Harness, with the limits of harness.py<br/>OpenCode, Claude Code or Codex"]
        WT[("Git worktree<br/>branch factory/&lt;task&gt;")]
        LG[("logs/<br/>runs, reports, usage")]
        D["Dashboard, dashboard.py<br/>shows it all; starts, retries, cancels and answers tasks"]
    end
    M(["Models"])
    MCP(["MCP servers, allowed tools only<br/>(through OpenCode)"])
    PR(["Pull request<br/>open_pr.py, GitHub or Azure DevOps"])

    Y -- "a goal" --> P
    Y -- "a task" --> TF
    P --> TF
    CF -.-> AO
    TF --> W
    W -- "coding task" --> LO
    W -- "question" --> AS
    LO --> WT
    LO --> H
    AS --> H
    LO --> LG
    AS --> LG
    LG --> D
    H --> M
    H --> MCP
    WT -- "ready" --> PR
```

- **You talk to one session** (or the terminal). It plans; the workers behind the watcher do the work.
- **Task files are the hand-over point.** A plan, a session or the dashboard writes them, and the watcher writes the
  result back. Only a single question can skip them, straight to `ask.py`.
- **Code runs in a worktree of its own; questions read a throwaway copy.** Your checkout is not touched.
- **Every role** (planner, worker, reviewers) reaches its model through the harness your settings give it.
- **Settings are read only from your home folder**, so a project you download cannot change them.
- **The dashboard reads** `logs/`, the task files, and the sessions Claude Code and OpenCode keep on this computer.
- Beside these: `learn.py` suggests rules from your sessions when you ask, and `agentops.py` sets everything up.

[CONTRIBUTING.md](../CONTRIBUTING.md) lists what each file does.

## 2. One task through the loop (`loop.py`)

You, a session or the planner writes a task file, `tasks/<name>.md`, with `title`, `allowed`
(files the worker may change), `checks` (commands that must pass) and `tier`. Then:

```mermaid
flowchart TD
    T["Task file"] --> W["New worktree, branch factory/&lt;name&gt;<br/>from the base branch, plus the code of the<br/>tasks it comes after"]
    W --> C["Worker<br/>run_worker.py: the tier's models in order,<br/>on OpenCode, Claude Code or Codex"]
    C -- "failed: once more, a tier up" --> C
    C -- ok --> R["Intermediate review, only reads<br/>review.py, and reviewers of your own"]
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
    V -- "a QUESTION for you" --> NY
    B --> U["A stronger model diagnoses<br/>(started by the watcher, at most 2 times)"]
    U -- "retry with notes" --> C
    U -- give up --> NY(["NEEDS YOU<br/>your answer on the dashboard continues it"])
    RD --> PR{"pull_requests setting"}
    PR -- ask --> P1["You read it on the dashboard's<br/>Changes page"]
    P1 -- "Merge, for a project<br/>without pull requests too" --> M2["Merged on this computer,<br/>nothing pushed"]
    P1 -- "Open pull request" --> P2
    PR -- auto --> P2["Branch pushed, PR opened"]
    M["You review and merge<br/>(AgentOps never merges by itself)"]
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

Every model call is recorded with its role and its tokens in `logs/usage.jsonl`; the dashboard's Spending page and
`python usage.py` total them per role, model, session, task or plan, with what was paid and the list-price estimate.

Every step writes to `logs/`; the dashboard (`python dashboard.py`, http://127.0.0.1:8777) reads those files.

## 3. One goal, several tasks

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
