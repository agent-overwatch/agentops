# The dashboard

```
python dashboard.py
```
Then open http://127.0.0.1:8777. The page works on a phone-sized screen too, and loads nothing from other sites.

**Now** is a timeline: one line per task on a shared clock, with "now" at the right edge. Tasks that need you come first, longest wait on top.

| On the line | Meaning |
|---|---|
| Solid green | Work that is done |
| Moving purple stripes | An agent is working |
| Still orange stripes | Waiting for you |
| Green, red or orange dot | It finished, a problem was found, or your turn began |

A plan shows its tasks as lines beneath it, so you see what ran side by side and what each task still waits for. The same goes for a session
with several agents. Finished plans leave the page. The chart covers 3 hours, or longer while something has been running for longer.
Click a line to open it: what is asked of you, the buttons for it, and the steps so far (code, review, fix, final checks).

- **A question** from a task `loop.py` blocked (its newest report, last 3 days, worktree still there): press one of the answers the reviewer
  suggests (`OPTION:` lines), or write your own and press **Send answer**. The answer is saved to `logs/answer-<report>.md` with the findings, and
  `loop.py --resume` goes on in the same folder (asks first; one answer per report).
- **A question from a Claude Code or OpenCode session** has to be answered in that app; the line shows what it asks.
- **Ready for a pull request**: a run `loop.py` marked ready. **Open pull request** pushes the branch and opens it (asks first). One part of a plan
  does not ask: the plan's last task opens the pull request.
- **Plan ready to read**: **Start the plan** hands its tasks to the watcher.
- A stopped task has **Try again**, a failed run **Run it again** (same task, tier and folder) and a running worker **Stop**. All ask first.

A Windows notification appears when a session or a blocked task asks you something.

**All tasks** lists the sessions of the last 24 hours, Claude Code ones and their subagents included (read from `~/.claude/projects`), and the task
files by status, with **Try again**, **Start the plan** and **Cancel**; these only rewrite the task file, and the watcher does the rest. Click a kind of work or
a repository to show only those. A session's own page has its tasks with fix rounds and list price (`+`: a model in it has no price), the log as it
grows, review reports, model handovers, and links to its pull requests and the last GitHub issue it named. A finished coding run also takes notes
there: **Send notes** starts a worker with them.

**New task** writes a task file for a repository named in `repos:` (asks first).

**Spending** totals calls, tokens and money per role and model for today, 7 and 30 days. List price is what the API would charge for those tokens, not
a bill. Sessions, agents, tasks and plans show their own under All tasks. The daily OpenRouter warning is $2.50 (`limits.openrouter_daily_usd` in the
settings changes it, and `AGENTOPS_DAILY_BUDGET` wins over that).

**Settings** lists the MCP tools and repositories; mistakes in the settings file show at the top of every page.

**From your phone.** The dashboard only listens on this computer, and can start and stop agents, so never put it on the open internet. A private
[dev tunnel](https://learn.microsoft.com/en-us/azure/developer/dev-tunnels/overview) opens only for the account that made it; Microsoft's relay
decrypts the traffic on its way. Install it with `winget install Microsoft.devtunnel`, then:

```
devtunnel user login --github
devtunnel create
devtunnel port create -p 8777 --protocol http --host-header 127.0.0.1:8777
devtunnel host
```
The `--host-header` part is needed: the dashboard refuses any other name. Open the address it prints and sign in with the same account. Never add
`--allow-anonymous`. It works while the computer is awake and `devtunnel host` runs; `devtunnel delete <id>` removes the tunnel.
To start it now and at every sign-in: `.\autostart.ps1` (undo with `.\autostart.ps1 -Remove`, which leaves the
running copy until you sign out). Tests: `python -m pytest -q tests`.
