# AgentOps: cheap coding workers, reviewed before anything is committed

A stronger model (Claude Code, or OpenCode with any model) writes the task, cheap models write the code in a git
worktree, and nothing is committed until the file, secret, test and review checks pass. A local dashboard shows every
session.

## You need

- Windows (the only platform tested), Python 3.11+, git
- [OpenCode](https://opencode.ai), signed in to a model provider, for the workers
- Claude Code, for the default final review (or set `roles.final.harness: opencode`)
- `gh`, optional, for issue links

## Set it up

```
git clone https://github.com/agent-overwatch/agentops
cd agentops
python -m pip install -r requirements.txt
python agentops.py init --provider copilot     # or openrouter, or local; leave it out to be asked
python agentops.py connect all                 # Claude Code and/or OpenCode, whichever you have
python agentops.py doctor                      # lists what is still missing, with the fix for each
```
`init` writes a short `~/.agentops/config.yaml` (never over an existing one) and offers the repositories it finds that
have a `tasks/` folder. Nothing signs in for you: `doctor` tells you which sign-in to do. `python agentops.py disconnect
all` undoes `connect`. Or ask a coding agent to "set this up using AGENTS.md".

## How it works

```
Claude: spec (tasks/<project>/<task>.md) ──► run_worker.py ──► opencode run (model tier) in the worktree
                                                │                      edits files, runs the task's checks
                                                ▼
                                   gate.py: scope · secrets · checks ──► Claude reviews the diff
                                                                            │ problems → review.md → next round
                                                                            ▼ good → Claude commits, pushes, opens PR
```

## Run the whole loop
```
python loop.py --repo C:/path/to/repo --task tasks/<project>/<task>.md [--tier cheap] [--final-model opus] [--base BRANCH]
```
One command: fetch `origin`, a `factory/<task>` worktree from `origin/main`, the worker, an intermediate review
with one fix round, `finish` (checks and a commit on the branch) and a final verdict. `--tier` defaults to the task
file's tier. `--base` starts from another branch; on a repository with no `origin` the fetch is skipped and the
checked-out branch is used unless `--base` names one. It prints `ready` (exit 0) or `blocked` (exit 1) and the path
of its report in `logs/loop-<task>-<time>.md`. Nothing is pushed, merged or changed on `main`.

## Hand off work
List the repository that holds the task files under `repos:` in `~/.agentops/config.yaml` and write the task file in
its tasks folder, `<repo>/tasks` unless the entry sets `tasks:`. The short form is `name: C:/path/to/repo`; the long
form is `name: {path: C:/path/to/repo, tasks: C:/path/to/shop-tasks}` (keep each tasks folder apart: one inside another
would start the same file twice). Put `status: todo` (and
`from: <your session id>` if you want its runs filed under that session), then run:

```
python loop.py --watch [--every 30] [--max 2]
```

It picks up todo files, runs the loop for each (passing the task's `base` branch when it has one), and writes `done`
or `blocked` back into the file. Files with no `status`, and files already `done`, `blocked` or `cancelled`, are left
alone; set one back to `todo` to retry. `Ctrl+C` stops the watcher and blocks its children as `stopped`. Add
`python loop.py --watch` to autostart next to the dashboard, or start it by hand. The dashboard's Tasks panel shows
running, todo, blocked and today's done files.

The final reviewer puts decisions it needs from you (design, scope) on `QUESTION:` lines. To go on after a block:
`python loop.py --repo ... --task ... --resume --notes answer.md` reuses the task's worktree and branch and gives the
worker your notes first; the rest of the loop runs as usual. The dashboard does this for you (below).

When the loop itself blocks a task at the worker, review, gate, finish or verdict step, the frontier model
(through the `roles.final` harness, `sonnet` by default) reads the task, report, worker result, review findings and
the worktree's changes (new files included) and decides whether better notes can fix it. If so it retries the task
with those notes (`loop.py --resume --notes`) in the same worktree, at most twice; each attempt's sources and answer
are written to `logs/unblock-<task>-<n>.md`. If notes cannot fix it, or the attempts are used up, the task stays
blocked with `reason: needs you: ...` and a `QUESTION:` line in its report. Set
`unblock_attempts:` (0 to 3, default 2; 0 turns it off) and optionally `unblock_model:` in `~/.agentops/config.yaml`;
interrupted or stopped tasks, missing `after` files, bad bases and failed fetches are never sent for diagnosis.

## Run a task
```
python run_worker.py --worktree C:/path/to/worktree --task tasks/<project>/<task>.md [--tier free|cheap|strong|local]
python run_worker.py ... --notes review.md        # revision round with Claude's review notes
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

## Suggested routine
1. Write a tight task with runnable `checks`.
2. A worker codes it. The gate runs the checks, so a failure costs no expensive model time.
3. One review pass; send its real findings back to the worker once.
4. After 2 worker rounds, fix what is left yourself.
5. Read the final diff. Auth, money, user data, security or deploy changes deserve a deeper review.

## Usage and list prices
Every model call is recorded in `logs/usage.jsonl` with its role (`coder`, `reviewer`, `final`, `investigation`,
`learner`; planner sessions are read from their transcripts), its model and its input, output and cache tokens. The
dashboard's Usage panel and `python usage.py --days 7 [--by role|model|session]` show what each role and model used,
what was actually paid and the list-price estimate. Prices are USD per 1M tokens: Claude models in `prices.json`
(with their `cache_read` and `cache_write` prices), OpenRouter models in `models.json` under `prices`. Nothing fetches
prices, so update those files by hand when a price changes; a model with no entry shows "no price", never a guess.

## Task file
```
---
title: What this task delivers
allowed: src/*, tests/*                  # globs the worker may change
forbidden: src/legacy/*                  # optional, plus the defaults in gate.py
checks: python -m pytest -q | python -m ruff check .
finish: python tools/bump_version.py     # optional, runs before the commit
tier: cheap
---
Instructions, interfaces, acceptance tests...
```

## More

- [The dashboard](docs/dashboard.md): live view, answering blocked tasks, usage
- [Configuration, safety and extras](docs/configuration.md): models, skills, knowledge, pull requests, task types
- [How it works](docs/how-it-works.md): pictures of the loop and of one session running several tasks

## Licence

MIT. `templates/ponytail.md` is from [ponytail](https://github.com/DietrichGebert/ponytail), MIT, see
`templates/ponytail.LICENSE`.
