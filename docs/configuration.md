# Configuration, safety and extras

`python agentops.py init` writes a short settings file; this page covers what else it can hold.

Everything is in `~/.agentops/config.yaml`; `config.example.yaml` shows every setting. A project you download cannot
change it. `python agentops.py doctor` lists what is missing, and names it does not know, so a typing mistake does not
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

| | Coder and reviewer of a change | Everyone else |
|---|---|---|
| OpenCode | edits in the worktree only; no web; no git commit or push, `gh`, `az`, `curl`, package installs | read, search |
| Claude Code | the same list of refused commands; edits in the worktree only; no web, no MCP servers | read, search |
| Codex | its own sandbox: writes in the worktree only, no network | its read-only sandbox |

- The lists of refused commands are guards, not walls: a coder has a shell, and it runs as you.
- **Codex can read every file your account can**, also outside the project. AgentOps cannot limit that.
- MCP servers (`tools`) work with OpenCode models only. Settings that would lose the `allow` list are refused.
- Codex support is built from its documentation and tested with sample output, not yet with a real sign-in.
- GitHub Copilot models run through OpenCode and need a Copilot licence on the account signed in there.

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
Can hold `roles`, `task_types`, `pull_requests`, `unblock_attempts` and `unblock_model`. A list replaces the general one.

## Limits

```yaml
limits:
  openrouter_daily_usd: 2.50     # the dashboard warns at this; AGENTOPS_DAILY_BUDGET overrides it
  stop_at_budget: false          # true: no new worker, question or plan starts once it is spent
  fix_rounds: 2                  # tries to fix what the gate, checks or final review found (0-5)
  worker_minutes: 40             # longest time for one model
  stall_seconds: 300             # silence before the next model takes over
```
Only what OpenRouter reports as charged counts. Subscriptions (Claude, Codex, Copilot) have limits of their own.

## Safety
- The worker's environment drops GitHub, Fly, AWS, Azure, Litestream, admin and Sentry variables, and the model keys of
  the other harnesses.
- `gate.py` fails the run if files outside `allowed` changed, a line looks like a credential, or a check fails.
- Workers never commit, push or merge. `finish.py` commits on the task's own branch.
- `checks` and `finish` commands run on your computer as you. Read those in a plan or a task you did not write.

## Skills, knowledge and tools

Under any role, and under `task_types`:

- `skills`: names (looked up in your `.claude/skills` and OpenCode skills folders, then the project's) or folder paths.
  Their text is added to that role's prompt, and a worker with a list cannot load other skills.
- `knowledge`: files to add to the prompt, relative to the project or full paths. Up to 40,000 characters each.
- `knowledge_bases`: full paths to index files. The role's prompt gets the index, and the documents in that folder are
  copied into the worktree (hidden from git) to open as needed. Up to 20 MB each. Everything a role reads goes to its
  model provider, so check that your documents may be sent there.
- `tools`: MCP servers in OpenCode's format, for the coder and reviewer (task types: next section). Servers in your own OpenCode settings stay
  available too. A tool that reaches the network gets around the workers' no-network rule.

A name or file that does not exist stops the run with a message.

**Per task.** A task header can add `skills:`, `knowledge:` and `knowledge_bases:` (comma-separated) to what its roles
already have. A task can only name skills, files inside the project, and bases listed under the top-level
`knowledge_bases:` setting (`name: path/to/index.md`), never other paths. The reviewer and final review get the same.

**What was used.** Each worker card on the dashboard shows what it was given and which knowledge base documents it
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
- Link a work item with `work_item: 123` in the task header, or write `AB#123` in the task.
- The dashboard links work items and pull requests, and shows the state of Azure DevOps pull requests.
- `python <agentops>/hosts.py`, run inside an Azure repository, lists the project's repositories.

Azure DevOps support is tested against sample data only, not yet against a real organisation. TFVC is not supported.
