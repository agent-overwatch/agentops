# The dashboard

```
python dashboard.py
```
Then open http://127.0.0.1:8777. The page works on a phone-sized screen too, and loads nothing from other sites.

The top line always says whether the watcher runs. When it stops, one Windows notification says so (a restart is not a stop), and tasks that
wait to start say how to start it: `python loop.py --watch`, or `.\autostart.ps1` to have it at every sign-in.

**Now** starts with **Next for you**: one question at a time, first the one that holds up the most tasks, then the oldest. It says which tasks wait for
your answer, and **Not now, show the next one** moves on. A question that comes in meanwhile does not push away the one you are reading.

Below it is a timeline of what is running: one line per task on a shared clock, with "now" at the right edge.

| On the line | Meaning |
|---|---|
| Solid green | Work that is done |
| Purple with a slow glow | An agent is working |
| Dark orange | Waiting for you |
| Green, red or orange dot | It finished, a problem was found, or your turn began |

A plan shows its tasks as lines beneath it, so you see what ran side by side and what each task still waits for. The same goes for a session
with several agents. While one task waits for you and others go on, the plan's own line stays purple, with an
orange dot where the wait began. Finished plans leave the page. **Settings**, "Bars on the timeline", has other looks for the orange and purple bars. The chart covers 3 hours, or longer while something has been running for longer.
Click a line to open it: what is asked of you, the buttons for it, and the steps so far (code, review, fix, final checks). **Click a step to
open that agent's log.**

**When you have time** holds what waits without a question: stopped tasks, plans ready to start and finished changes. One
problem that stopped several tasks, such as the same failing check, is one line with **Try all again**.

**Decided for you** lists what the final reviewer settled without asking in the last 3 days, and questions about a change that passed as it is
("Left as it is"). Say what it should be instead and **Change it** writes a small task that starts from that task's code (asks first).
**Clear this list** only hides it. Settings, "How much it asks you", says what may be decided.

- **A question** from a task `loop.py` blocked (its newest report, last 3 days, worktree still there): press one of the answers the reviewer
  suggests (`OPTION:` lines), or write your own and press **Send answer**. The answer is saved to `logs/answer-<report>.md` with the findings, and
  `loop.py --resume` goes on in the same folder (asks first; one answer per report).
- **A question from a Claude Code or OpenCode session** has to be answered in that app; the line shows what it asks.
- **Finished and checked**: a run `loop.py` marked ready. **See the change** opens it on the Changes page. One part of a plan does not ask: the
  plan's last task holds the whole change.
- **Plan ready to read**: **Start the plan** hands all its tasks to the watcher. A plan is a folder with a `PLAN.md`; a waiting task
  anywhere else has **Start**, which starts that task only.
- A stopped task has **Try again**, a failed run **Run it again** (same task, tier and folder) and a running task **Stop**. All ask first.
  Stop ends the whole task, not only the worker: its file says `cancelled`, so no diagnosis and no other model follows. **Try again** goes
  on in the folder it left.

**Dismiss** hides a line that waits for you until something new is asked; **Show again** at the bottom brings back what you dismissed.

A Windows notification appears when a session or a task asks you something; several questions at one time are one notification. Tasks that stopped
without a question are told together, at most once in half an hour.

**Changes** lists every finished change that is not merged yet, however old. Open one to read its lines file by file, with what the final
review said. Then:

- **Merge into main** (or the branch your project folder is on) merges it on this computer and pushes nothing. Only the commit that was checked is
  merged: a branch that changed afterwards is refused, and so is a merge over work in that folder that you have not saved.
- **Make it fit main** shows when main changed the same lines meanwhile. It writes a `type: join` task: an agent puts both together on a branch of
  its own, and the result is checked and listed here like any other.
- **Ask for something different** writes a small task that starts from this change.
- **Open pull request** pushes the branch and opens one, for a project on GitHub or Azure DevOps.
- **Put aside** moves it to the bottom of the list; nothing is deleted.

Merging, new tasks and pull requests ask first.

**All tasks** opens with a line of dots per plan: green is finished, red stopped, orange waits for you to start it, purple runs, hollow is up next.
Below it are the sessions of the last 24 hours, Claude Code ones and their subagents included (read from `~/.claude/projects`), and the task
files by status, with **Try again**, **Start the plan** and **Cancel**; these only rewrite the task file, and the watcher does the rest. A running one has **Stop**. Click a kind of work or
a repository to show only those. A session's own page has one line per task with its steps (Code, Review, Checks), each a link to that agent's log,
fix rounds and list price (`+`: a model in it has no price), the log as it grows, review reports, model handovers, and links to its pull requests and
the last GitHub issue it named.

**An agent's page** has the whole log of a worker (the last 200 lines for a Claude Code subagent), what the checks said, its report, and links to the
other rounds of the same task. A finished coding run also takes notes there: **Send notes** starts a worker with them.

**Close** takes a session off the page for good, also when it becomes active again: no notifications, and its tasks leave Now. It only hides: nothing
is stopped or deleted, and its cost still counts. **Closed sessions**, at the bottom of All tasks, has **Reopen**. Closing "Workers with no Claude
session recorded" puts away the runs it has now; later ones show up again. What you close or dismiss is kept in `logs/board.json`.

**Cost estimate** on a session's page splits its work into planning, subagents, coding, review, final review and diagnosis; an agent's page does the
same for its task. A Claude subscription has no price per call, so these are the list prices the API would charge, not a bill. Planning is the session
itself, so it counts towards the session and not towards one task.

**New task** writes a task file for a repository named in `repos:` (asks first). Beside the form it shows the steps the task will go through and the
model of each.

**Settings** changes `~/.agentops/config.yaml`, for all repositories or for one of them. The agents stand in the order they work; click one for its
models, skills and documents. Switches and numbers below save as soon as you change them, with **Undo**. Every setting says
where its value comes from, and **Use the built-in** or **Use the general setting** puts it back. A change is tried on a copy first: a wrong one is
refused with the reason and nothing is saved. Other lines and comments stay as they are, the last 20 versions are kept in
`~/.agentops/backups` (they hold what the file held, tokens too), and a list you change here is not saved over
one that was edited in the file meanwhile. New tasks use the change; nothing has
to be restarted. Tokens, instructions and the commands of tool servers are not on the page: edit the file for those.

To **add a repository**, press **Browse** and pick its folder in the window that opens (only on the computer AgentOps runs on; from a phone, type the
path). A folder without git gets it: AgentOps makes a first commit of your files and leaves out what may hold secrets, such as `.env`, and downloaded
packages. It says so first, with how many `todo` tasks the watcher will start right away. The watcher notices a new repository by itself.

**Tool servers** lists those already set up in OpenCode or Claude Code. **Add** starts the server once to ask for its tools, all switched off. Switch on
the ones that only read, then choose the server under Investigation. More in [the configuration page](configuration.md#mcp-tools-for-investigation).

**Skills** finds skills and folders of documents. **Scan** reads your Claude, Codex and OpenCode skills, their plugins, the repositories and any folder
you add under "Look in more folders"; it changes nothing and asks no model. The search puts a match in the name first, then the description, then
the text; the tabs under it narrow the results to one place. Click a result to read what a worker would get and to press the agents that should always
have it, for all repositories or one; press again to take it back. "Let the planner choose it" lets `plan.py` pick it for a task that
needs it. A skill from a plugin or another project is copied to `~/.agentops/skills` (only its `SKILL.md`, which is all a worker reads), so an update cannot
change it. What you add is sent to that role's model provider.

**Spending** shows what costs most as bars, and totals calls, tokens and money per role and model for today, 7 and 30 days. List price is what the API would charge for those tokens, not
a bill. Sessions, agents, tasks and plans show their own under All tasks. The daily OpenRouter warning is $2.50 (`limits.openrouter_daily_usd` in the
settings changes it, and `AGENTOPS_DAILY_BUDGET` wins over that).

Mistakes in the settings file show at the top of every page.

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

To start it now and at every sign-in: `.\autostart.ps1`, which also starts `python loop.py --watch` minimised so tasks keep being
picked up (undo with `.\autostart.ps1 -Remove`, which leaves the running copies until you sign out). Tests: `python -m pytest -q tests`.
