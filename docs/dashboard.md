# The dashboard

```
python dashboard.py
```
Then open http://127.0.0.1:8777: one pipeline line per session (Plan, Code, Review, Checks, PR) with its ID and tags; click a session for its full view with model handovers, tool
calls as they happen, and cost. A Windows notification appears when a session asks you a question. Claude Code sessions and their subagents from the last 24 hours (read from
`~/.claude/projects`) appear too, with their tokens and list price. Each session lists links to the pull requests Claude Code recorded for it, and to the last GitHub issue it named or opened with `gh issue`.

When a session runs workers in several folders at the same time, a git-style branch per folder drops from Code and merges back up into Review: green when passed, slowly
breathing yellow while it is still being coded, reviewed or fixed, with what it does (its task title), list price and fix rounds beside it (`+` after the price: a model in it has no price; hover for the tokens).

Running workers have a Stop button, failed coding runs a Re-run button (same task, tier and folder; asks first).
A finished coding run also takes fix notes: type them in its detail view and press **Send fix notes**. A run that
`loop.py` marked ready shows **Open PR** (asks first). The Tasks panel has **Start plan** on a
plan that waits for you, **Retry** on a blocked or cancelled task and **Cancel** on a waiting one; they only rewrite the
task file, and the watcher does the rest. The **New task** form writes
a task file for a repository named in `repos:` (asks first).

Every agent box and session row carries a small badge for the kind of work (DEV, INVESTIGATE, SUPPORT, LEARN, UNKNOWN, or another task type's name); click one to show only sessions of that kind, click it again or "show all" to clear.

**Needs your answer.** A task `loop.py` blocked (the newest report of each task, last 3 days, worktree still there)
shows at the top with the reviewer's `QUESTION:` lines and why it stopped. Type an answer and press **Answer and
continue**: it is saved to `logs/answer-<report>.md` with the findings and `loop.py --resume` goes on in the same
folder (asks first; one answer per report). A new block shows up again, with a desktop notification. This reaches
AgentOps tasks only, not a Claude Code session you have open.

**Tokens and cost.** Every session, agent box and task shows its tokens and list price, and the Tasks panel starts with a total per plan: planning, every
task and the final step, over the last 30 days. List price is what the API would charge for those tokens, not a bill. The Usage panel totals calls, tokens and money per role and model for today, 7 and 30 days; the daily OpenRouter warning is $2.50
(`limits.openrouter_daily_usd` in the settings changes it, and `AGENTOPS_DAILY_BUDGET` wins over that).

To start it now and at every sign-in: `.\autostart.ps1` (undo with `.\autostart.ps1 -Remove`, which leaves the
running copy until you sign out). Tests: `python -m pytest -q tests`.
