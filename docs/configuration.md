# Configuration, safety and extras

`python agentops.py init` writes a short settings file; this page covers what else it can hold.

## Safety
- `templates/opencode.json` is copied into the worktree (and hidden from git): file edits allowed; no web access, no
  paths outside the worktree, no git commit/push/checkout/reset, no gh / fly / curl / wget / package installs.
- The worker's environment drops GitHub, Fly, AWS, Azure, Litestream, admin and Sentry variables.
- `gate.py` fails the run if files outside `allowed` changed, a line looks like a credential, or a check fails.
- Workers never commit. Claude reviews, commits and opens the PR.

## Models (`models.json`)
Each tier is a fallback chain. A model that stalls (no events for `--stall` seconds), hits a rate limit, errors, or
answers without using any tool is skipped for the next one. Every event is logged to `logs/` with tokens and cost.

Gotcha: `opencode run` waits for stdin when it isn't attached to a terminal; the runner closes stdin.

## Settings and OpenCode

Models are set in `~/.agentops/config.yaml` (copy `config.example.yaml`; needs `pip install pyyaml`).
`python setup_opencode.py` adds an `agentops` agent and a plugin to OpenCode, so OpenCode can be the orchestrator
with any model it offers. `--remove` takes them out. The board shows OpenCode sessions next to Claude Code ones.
GitHub Copilot models need the account signed in to OpenCode to have a Copilot licence.
With `roles.final.harness: opencode`, the whole loop runs without Claude.

## Skills, knowledge and tools

In `~/.agentops/config.yaml`, under `roles.coder`, `roles.reviewer` or `roles.final`:

- `skills`: names (looked up in your `.claude/skills` and OpenCode skills folders, then the project's) or folder paths.
  Their text is added to that role's prompt, and a worker with a list cannot load other skills.
- `knowledge`: files to add to the prompt, relative to the project or full paths. Up to 40,000 characters each.
- `knowledge_bases`: full paths to index files. The role's prompt gets the index, and the documents in that folder are
  copied into the worktree (hidden from git) to open as needed. Up to 20 MB each. Everything a role reads goes to its
  model provider, so check that your documents may be sent there.
- `tools`: MCP servers in OpenCode's format, for the coder and reviewer. Servers in your own OpenCode settings stay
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
