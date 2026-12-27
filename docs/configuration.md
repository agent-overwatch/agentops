# Configuration, safety and extras

`python agentops.py init` writes a short settings file; this page covers what else it can hold.

Everything is in `~/.agentops/config.yaml`; `config.example.yaml` shows every setting. A project you download cannot
change it. Most of it can be changed on the dashboard's Settings page, which keeps your comments; tokens and the
commands of tool servers only in the file itself. `python agentops.py doctor` lists what is missing, and names it does not know, so a typing mistake does not
pass unnoticed.

## Roles, harnesses and models

A harness is the program that runs a model: `opencode`, `claude-code` or `codex`.

| Role | Does | Default |
|---|---|---|
| `coder` | writes the code | OpenCode, the tiers in `models.json` |
| `reviewer` | first review of a change; checks answers | OpenCode, the `review` tier |
| `final` | the verdict before a task is ready | Claude Code, `opus` |
| `planner` | splits a goal into tasks | the models of `final` |
| `learner` | suggests rules from your sessions, when you ask | none |
| a name of your own with `kind: review` | one more review, with your instructions | the reviewer's models |

```yaml
roles:
  coder:
    harness: claude-code
    models: [haiku]                        # tried in order: the next one takes over on an error, a limit or a stall
    tiers: {strong: [sonnet, "codex:gpt-6.2"]}   # harness:model picks another harness for one model
    instructions: Prefer the standard library.
    ponytail: true                         # the built-in "smallest change" rules; false leaves them out
    escalate: true                         # repeated failures move free -> cheap -> strong
  final: {harness: opencode, models: [github-copilot/gpt-6.2-sol]}
  security:
    kind: review
    models: ["claude-code:opus"]
    instructions: Look only for ways to read another customer's data.
```

What each harness allows:

| | Coder | Everyone else, also the first reviewer of a change |
|---|---|---|
| OpenCode | edits in the worktree only; no web; no git commit or push, `gh`, `az`, `curl`, package installs | read, search |
| Claude Code | the same list of refused commands; edits in the worktree only; no web, no MCP servers | read, search |
| Codex | its own sandbox: writes in the worktree only, no network | its read-only sandbox |

- The lists of refused commands are guards, not walls: a coder has a shell, and it runs as you.
- **Codex can read every file your account can**, also outside the project. AgentOps cannot limit that.
- MCP servers (`tools`) work with OpenCode models only. Settings that would lose the `allow` list are refused.
- Codex support is built from its documentation and tested with sample output, not yet with a real sign-in.
- GitHub Copilot models run through OpenCode and need a Copilot licence on the account signed in there.

**Keeping your code with one provider.** `providers` lists the only ones that may get it, by the part of a model's name before
the first `/`, or `claude-code` or `codex`:

```yaml
providers: [github-copilot]
```
Built-in models of anyone else are then gone from the choices, a setting that names one is refused, and AgentOps checks
again right before each model starts. OpenCode gets the same list. Without `providers`, a task can still ask for any tier in
`models.json`. `init` writes it for Copilot, Claude Code and local models; `python agentops.py doctor --copilot` says what an older
settings file still lets through. It says who AgentOps sends to, not which company runs the model behind that provider.

`python setup_opencode.py` adds an `agentops` agent and a plugin to OpenCode, so OpenCode can be the one you talk to;
`--remove` takes them out.

## Settings per project

```yaml
repos:
  shop:
    path: C:/shop
    settings:                              # laid over the settings above for work in this repository
      pull_requests: auto
      roles: {coder: {models: [github-copilot/gpt-6-luna]}}
```
Can hold `providers` (only to leave some out), `roles`, `task_types`, `pull_requests`, `questions`, `unblock_attempts`, `unblock_model`, `skills` and `knowledge_bases`. A list replaces the general one.
The watcher reads this list again at every scan, so a repository you add or remove counts without a restart.

## Limits

```yaml
limits:
  openrouter_daily_usd: 2.50     # the dashboard warns at this; AGENTOPS_DAILY_BUDGET overrides it
  stop_at_budget: false          # true: no new worker, question or plan starts once it is spent
  tasks_per_day: 0               # most tasks the watcher starts in a local day, coding and questions (0-1000); 0 is no limit
  fix_rounds: 2                  # tries to fix what the gate, checks or final review found (0-5)
  worker_minutes: 40             # longest time for one model
  stall_seconds: 300             # silence before the next model takes over
```
Only what OpenRouter reports as charged counts toward `openrouter_daily_usd`; subscriptions (Claude, Codex, Copilot) have
limits of their own there. `tasks_per_day` works for every provider: it counts the different tasks started today (from
`logs/usage.jsonl`, plus the ones running now), and leaves further `todo` tasks waiting until the next local day. A task
that already started today may start again, for example on a retry.

## How much it asks you

`questions` says what the final review may settle without you, for all repositories or one:

- `all`: every open point is a question, and the task waits for your answer.
- `important` (default): the reviewer decides small things (a wording, a limit, an edge case) the way that changes least, and asks
  about what you would clearly notice or could not easily undo.
- `stuck`: it asks only when there is no way to go on. A single question with suggested answers gets the first one.

Money, deleting, publishing, merging, pull requests, passwords, private data and security are always asked, whatever the
setting: `decisions.py` turns such a decision back into a question by the words in it, also when the model did not. That check
knows English words only. What was decided is in the task's report and on the dashboard, where you can change it.

## Bars on the timeline

```yaml
timeline:
  waiting: soft                  # tasks that wait for you: soft, line, fade, outline or stripes
  running: glow                  # agents at work: glow or stripes
```
For the whole computer. The dashboard's **Settings** page shows a sample of each and changes them with a click.

## Safety
- The worker's environment drops GitHub, Fly, AWS, Azure, Litestream, admin and Sentry variables, and the model keys of
  the other harnesses.
- `gate.py` fails the run if files outside `allowed` changed, a line looks like a credential, or a check fails. The checks do
  not run when one of the first two is wrong, and the files are looked at again after `finish` commands and the checks, right
  before the commit. A `finish` command may only change files the task lists in `allowed`.
- What looks like a credential is taken out of reports, notes, new run logs, pull request texts and the prompt of a diagnosis: they
  say where it is (`app.py line 3 looks like an API key`) and never repeat it. This goes by known shapes, so a plain word
  used as a password can slip through. A model that reads a file in the project still sees what is in it.
- Workers never commit, push or merge. `finish.py` commits on the task's own branch.
- Programs that a worker or a check starts and leaves running are stopped when the run ends, and named under "Left
  running" in its result and in the task's report (Windows). One started through Task Scheduler, a service or WMI is not
  caught.
- `checks` and `finish` commands run on your computer as you. Read those in a plan or a task you did not write.

## Skills, knowledge and tools

Under any role, and under `task_types`:

- `skills`: names (looked up in your `.claude/skills` and OpenCode skills folders, `~/.agentops/skills`, then the project's) or folder paths.
  Their text is added to that role's prompt, and a worker with a list cannot load other skills.
- `knowledge`: files to add to the prompt, relative to the project or full paths. Up to 40,000 characters each.
- `knowledge_bases`: full paths to folders of documents, or to an index file in one. The role's prompt gets the index (that file, the
  folder's `index.md`, or a list of file names and titles made for the run), and the documents in that folder are
  copied into the worktree (hidden from git) to open as needed. Up to 20 MB each. Everything a role reads goes to its
  model provider, so check that your documents may be sent there.
- `tools`: MCP servers in OpenCode's format, for the coder and reviewer (task types: next section). Servers in your own OpenCode settings stay
  available too. A tool that reaches the network gets around the workers' no-network rule.

A name or file that does not exist stops the run with a message.

**Per task.** A task header can add `skills:`, `knowledge:` and `knowledge_bases:` (comma-separated) to what its roles
already have. A task can only name skills, files inside the project, and bases listed under the top-level
`knowledge_bases:` setting (`name: path/to/folder`), never other paths. The reviewer and final review get the same.

**The planner's choice.** `plan.py` may give a task at most two skills and two knowledge bases, and only ones you offer:

```yaml
skills:
  offer:
    systematic-debugging:                  # empty: the skill's own description says when to use it
    house-style: any change to a page a customer sees
  folders: [C:/Users/you/notes]            # where the dashboard's search looks besides the usual places
knowledge_bases:
  payments: C:/docs/payments
```

**Finding them.** The dashboard's Skills page scans this computer for both and puts one to use with a click; see
[the dashboard](dashboard.md).

**What was used.** Each agent's page on the dashboard shows what it was given and which knowledge base documents it
opened. A document that was listed by another command than `read` or a shell command is not counted.

## Support, investigation and other tasks

```
python ask.py --list
python ask.py --type investigation --question-file q.md --project C:/path/to/repo
```
Or as a task file with `type: investigation` and `status: todo`: the watcher runs it, several at a time, and writes the
answer to `logs/findings-<task>-<time>.md`. A task that comes `after` it gets those findings.

A worker answers from a throwaway, read-only copy of the project (ignored files such as `.env` are left out) plus the
type's skills and knowledge; the reviewer checks the answer and it is revised once if needed. In OpenCode the
`agentops` agent picks development, support or investigation for you; `python setup_opencode.py --default` makes
OpenCode start with it. Add your own types under `task_types` in the settings file. These tasks cannot run commands
or browse. The only outside tools they can use are the MCP tools you allow.

### MCP tools for investigation

Register a server in `~/.agentops/config.yaml`, say which of its tools are allowed, and name it on a task type:

```yaml
mcp_servers:
  ado:                                  # letters, digits and hyphens
    type: local
    command: [your-ado-mcp-server]
    environment: {TOKEN_NAME: <read-only token>}
    allow: [list_runs, "get_*"]         # nothing is allowed unless listed

task_types:
  investigation:
    tools: [ado]
```

A server you already use in OpenCode or Claude Code (your own settings there, not a project's) does not have to be described again:

```yaml
mcp_servers:
  issue-tracker:
    from: claude-code                   # or opencode
    allow: [list_issues]
```
Its command and token stay where they are and are read each time. Capitals and `_` in its name become small letters and `-`. The dashboard's Settings
page writes this for you. If the server is removed there, AgentOps says so and goes on without it.

`python mcp_tools.py list` starts each local server and saves its tool names; the dashboard shows them as allowed or
blocked. Listing remote servers is not supported yet. Your main OpenCode chat has its own MCP settings.

**Before you connect a server:**
- Whatever a server returns, and anything you put in these settings, may reach the AI provider. Tool results are also
  kept in `logs/`.
- AgentOps does not redact. Removing secrets and private data from results is the job of each MCP server.
- Give the server a login that can only read. The `allow` list is a second lock, not the only one.

## Learning from sessions

```
python learn.py --project C:/path/to/repo          # draft suggestions from the last week's sessions
python learn.py --project C:/path/to/repo --accept 1
```
The learning agent reads, for one project, what you said in its sessions, what reviews found and what failed, and
suggests rules, skills, documentation and task-writing changes. A suggestion needs to show up in two sessions. Nothing
is used until you accept it, and accepted rules (at most 20) go into `~/.agentops/learning/<project>/lessons.md`, which
workers read. It runs only when you ask, on the model in `roles.learner`; `--show` prints what would be sent. Lines that
look like keys are removed, but the rest is your own words, so pick a provider you allow for them.

## Pull requests: GitHub and Azure DevOps

The host is read from each repository's `origin` address. AgentOps stores no token.

- GitHub: sign in with `gh auth login`.
- Azure DevOps, without any extra tool: put a personal access token (scope Code: read and write) under
  `azure_devops: {token: ...}` in `~/.agentops/config.yaml`, or in the `AZURE_DEVOPS_EXT_PAT` environment variable,
  which wins. It is sent only to `https://dev.azure.com`. The file is plain text, and a worker's shell runs as you,
  so the rule that stops workers reading it is a guard, not a wall: give the token a short expiry.
- Azure DevOps with the CLI instead: set no token, `az extension add --name azure-devops`, `az login`.

- `pull_requests: ask` (default): a ready task prints the command, `python open_pr.py --worktree PATH`.
- `pull_requests: auto`: the branch is pushed and the pull request opened as soon as the task is ready.
- Only a branch that passed checks, gate and final review, unchanged since. Never the default branch, never a force
  push, never an approval or merge. Workers cannot run `git push`, `gh`, `az` or `open_pr.py`.
- A task starts from your own default branch when that is ahead of `origin`. Its pull request would then also publish those commits,
  so it is not opened, with either setting, until you push them or run the command with `--with-local`.
- Link a work item with `work_item: 123` in the task header, or write `AB#123` in the task.
- The dashboard links work items and pull requests, and shows the state of Azure DevOps pull requests.
- `python <agentops>/hosts.py`, run inside an Azure repository, lists the project's repositories.

Azure DevOps support is tested against sample data only, not yet against a real organisation. TFVC is not supported.
