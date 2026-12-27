# AgentOps: cheap agents do the work, stronger ones check it

Give it a goal or a task. Cheap models write the code in a git worktree of its own, or answer a question from a read-only
copy of the project; reviews and a safety gate check the result; and what they find goes back to be fixed. Work that
splits runs side by side and is put together at the end. A local dashboard shows every session.

## You need

- Windows (the only platform tested), Python 3.11+, git
- At least one of these, signed in: [OpenCode](https://opencode.ai) (any provider, including GitHub Copilot and local
  models), Claude Code, or Codex. Each role can use a different one. MCP tools need OpenCode.
- `gh`, optional, for issue links

## Set it up

```
git clone https://github.com/agent-overwatch/agentops
cd agentops
python -m pip install -r requirements.txt
python agentops.py init --provider copilot     # or openrouter, claude, local; leave it out to be asked
python agentops.py connect all                 # Claude Code and/or OpenCode, whichever you have
python agentops.py doctor                      # lists what is still missing, with the fix for each
```
`init` writes a short `~/.agentops/config.yaml` (never over an existing one) and offers the repositories it finds that
have a `tasks/` folder. Nothing signs in for you: `doctor` tells you which sign-in to do. `python agentops.py disconnect
all` undoes `connect`.

### Or let OpenCode set it up

1. Install Python, git and OpenCode, and sign in to your model provider with `opencode auth login`.
2. `git clone https://github.com/agent-overwatch/agentops`, `cd agentops`, then `opencode`.
3. Paste this, with your own project's folder:
   ```
   Set this up using AGENTS.md. I use GitHub Copilot only.
   Connect OpenCode and add my project at C:/path/to/my-project.
   Ask me before you run autostart.ps1.
   ```
   It stops where it needs you, such as for a sign-in.
4. Close OpenCode and open it again in your project, so it finds the new agent. Switch to the **agentops** agent with Tab and
   say what you want built. Follow the work on http://127.0.0.1:8777.

With GitHub Copilot, OpenCode is all you need. The `openrouter` setup also uses Claude Code, for plans and the final review.

## Use it

```
python loop.py --watch                                      # keep this running: it starts the tasks
python plan.py --repo C:/path/to/repo --goal "Add CSV export to the reports page"
python plan.py --repo C:/path/to/repo --start add-csv-export-to-the
python dashboard.py                                         # http://127.0.0.1:8777
```
`plan.py` reads the project and writes a plan: one task when that is enough, several side by side when the work splits.
Nothing starts until you start the plan, on the dashboard or with `--start`; `--go` skips that. **A plan's `checks` are
commands that run on your computer, so read them before you start it.** After `connect`, a Claude Code or OpenCode
session can do the same: ask it to hand the work to AgentOps.

```
goal ─► plan ─┬─► task: worker ─► review ─► gate ─► checks ─► final review ─┬─► join ─► branch ready for a pull request
              └─► task: ...            ▲ problems go back to the worker     ┘
```

| You want | Task type |
|---|---|
| code changed | `development` |
| to know why or how something is, also through MCP servers | `investigation` |
| an answer for a user | `support` |
| something else that only reads | your own, under `task_types` |

## Run the whole loop
```
python loop.py --repo C:/path/to/repo --task tasks/<project>/<task>.md [--tier cheap] [--final-model opus] [--base BRANCH]
```
One command: fetch `origin`, a `factory/<task>` worktree from the newest default branch (your own when it holds everything
`origin` has, so what you merged on this computer is in it), the worker, an intermediate review with
one fix round, the gate, `finish` (checks and a commit on the branch) and a final verdict. What the gate, the checks or the
verdict find goes back to the worker, `limits.fix_rounds` times (2), on a stronger tier after the first. `--tier` defaults to the task
file's tier. `--base` starts from another branch; on a repository with no `origin` the fetch is skipped and the
checked-out branch is used unless `--base` names one. It prints `ready` (exit 0) or `blocked` (exit 1) and the path
of its report in `logs/loop-<task>-<time>.md`. Nothing is pushed, merged or changed on `main`:
the dashboard's Changes page shows what was made and merges it when you say so.

## Hand off work
List the repository that holds the task files under `repos:` in `~/.agentops/config.yaml` and write the task file in
its tasks folder, `<repo>/tasks` unless the entry sets `tasks:`. The short form is `name: C:/path/to/repo`; the long
form is `name: {path: C:/path/to/repo, tasks: C:/path/to/shop-tasks}` (keep each tasks folder apart: one inside another
would start the same file twice). Put `status: todo` (and
`from: <your session id>` if you want its runs filed under that session), then run:

```
python loop.py --watch [--every 30] [--max 2] [--max-reading 4]
```

It picks up todo files, runs the loop for each coding task and `ask.py` for each question, and writes `done` or `blocked`
back into the file, with the report in `result`. Files that say `planned`, `done`, `blocked` or `cancelled`, or have no
`status`, are left alone. Set one back to `todo` to retry: it goes on in the worktree it had. Two coding tasks that may
change the same files do not run at once. `Ctrl+C` stops the watcher and blocks its children as `stopped`.
`.\autostart.ps1` makes sign-in shortcuts for the dashboard and for the watcher (minimised). `-NoStart` only creates
them, `-Folder PATH` puts them elsewhere, and `-Remove` deletes both. The dashboard's All tasks page shows the files by
status, and starts plans. If the watcher ends while a task still runs, the next one picks up its result. A task that was
cut off, for example by a restart of the computer, starts again by itself once when the watcher starts, in the worktree it
had. If it is cut off again, it becomes `blocked` with the reason `interrupted again ...` and waits for you.

To start from an issue or work item, write a draft task file from it first:
`python from_issue.py --repo C:/path/to/repo --number 12`. It saves the text as a `planned` task with no `allowed` or
`checks`; read it, add those, then set it to `todo` or start its plan.

The final reviewer settles small open points itself (`DECIDED:` lines) and puts decisions it needs from you on `QUESTION:` lines, with suggested
answers on `OPTION:` lines; `questions:` in the settings says how much it asks ([details](docs/configuration.md#how-much-it-asks-you)). To go on after a block:
`python loop.py --repo ... --task ... --resume --notes answer.md` reuses the task's worktree and branch and gives the
worker your notes first; the rest of the loop runs as usual. The dashboard does this for you (below).

When the loop itself blocks a task at the worker, review, gate, finish or verdict step, the frontier model
(through the `roles.final` harness, `sonnet` by default) reads the task, report, worker result, review findings and
the worktree's changes (new files included) and decides whether better notes can fix it. If so it retries the task
with those notes (`loop.py --resume --notes`) in the same worktree, at most twice; each attempt's sources and answer
are written to `logs/unblock-<task>-<n>.md`. If notes cannot fix it, or the attempts are used up, the task stays
blocked with `reason: needs you: ...`, and a `QUESTION:` line in its report when there is something to answer. A question the final
review asked you goes straight to you: the diagnosis never answers it. Set
`unblock_attempts:` (0 to 3, default 2; 0 turns it off) and optionally `unblock_model:` in `~/.agentops/config.yaml`;
interrupted or stopped tasks, missing `after` files, bad bases and failed fetches are never sent for diagnosis.

## Run a task
```
python run_worker.py --worktree C:/path/to/worktree --task tasks/<project>/<task>.md [--tier free|cheap|strong|local]
python run_worker.py ... --notes review.md        # another round with review notes
                                                 # (start them with "## In plain words" bullets: the dashboard shows those)
python gate.py --worktree ... --task ...          # re-run only the checks
```
Each run writes `logs/<task>-<time>.result.md`: status, gate, checks, cost, the worker's summary and the next step.
Read it instead of the raw `.jsonl` event log. `--quiet` prints one line; read the file it names only when you need
details (keeps an orchestrating session's context small).

## Intermediate review
```
python review.py --worktree C:/path/to/worktree [--base main]
```
The `review` tier reviews the diff against `--base` for bugs and security and prints the findings. `--quiet` prints one
line; read the file it names only when you need details (keeps an orchestrating session's context small).

## Usage and list prices
Every model call is recorded in `logs/usage.jsonl` with its role (`planner`, `coder`, `reviewer`, `final`, `unblock` for the
diagnosis of a blocked task, `learner`, a task type such as `investigation`, or the name of a reviewer of your own), its model and its input, output and cache tokens. The
sessions you talk to are read from their own transcripts and also count as `planner`, their
sub-agents as `planner-helper`. The
dashboard's Spending page and `python usage.py --days 7 [--by role|model|session|task|plan]` show what each used, what was
actually paid and the list-price estimate. The dashboard shows the same per session, agent, task and plan; a task's
total covers its coding, reviews, final verdict and diagnosis when it was blocked, and a plan's also the planning. Prices are USD per 1M tokens: Claude models in `prices.json`
(with their `cache_read`, `cache_write` and one-hour `cache_write_1h` prices), OpenRouter models in `models.json` under `prices`. Nothing fetches
prices, so update those files by hand when a price changes; a model with no entry is never guessed:
it shows "no price", and a total says how many models it leaves out ("$0.13 + 1 model without a price"). Claude Haiku
5.5 costs more for prompts over 100K tokens; the estimate uses the normal price.

## Task file
```
---
title: What this task delivers
type: development                        # the default; or investigation, support, your own type, or join
allowed: src/*, tests/*                  # globs the worker may change (coding only)
forbidden: src/legacy/*                  # optional, plus the defaults in gate.py
checks: python -m pytest -q | python -m ruff check .
finish: python tools/bump_version.py     # optional, runs before the commit; may change only files in `allowed`
tier: cheap                              # free, cheap or strong
after: earlier-task                      # optional: starts when that is done, with its code or findings
status: todo                             # hands it to the watcher
---
Instructions, interfaces, acceptance tests...
```
Also optional: `base` (a branch to start from), `work_item` (an Azure DevOps number), `pull_request: no` (never open one by
itself), and `skills`, `knowledge` and `knowledge_bases` ([what they add](docs/configuration.md#skills-knowledge-and-tools)).

`type: join` merges the branches of the tasks in `after` and tests the result; a worker settles conflicts, except where one
side deleted a file: that is left to you. Its `allowed` must cover the files of all of them.

## More

- [The dashboard](docs/dashboard.md): live view, answering blocked tasks, usage
- [Configuration, safety and extras](docs/configuration.md): harnesses, models, reviewers of your own, skills, knowledge,
  MCP tools, settings per project, limits, pull requests
- [How it works](docs/how-it-works.md): pictures of the parts, of the loop and of a goal split into several tasks

## Licence

MIT. `templates/ponytail.md` is from [ponytail](https://github.com/DietrichGebert/ponytail), MIT, see
`templates/ponytail.LICENSE`.
