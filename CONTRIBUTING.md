# Contributing

Bug reports, ideas and pull requests are welcome. Start with an issue labelled `good first issue`, or open one to say
what you want to change before doing a large piece of work.

## Set up

```
git clone https://github.com/agent-overwatch/agentops
cd agentops
python -m pip install -r requirements.txt pytest ruff
```
You do not need any model sign-in to run the tests.

## Before a pull request

```
python -m ruff check --select F .
python -m pytest -q tests
```

- Keep the change small and focused, and add a test for new logic.
- AgentOps runs model-written code and can publish branches. If you touch permissions, credentials, shell commands,
  `gate.py`, `changes.py` or `open_pr.py`, say in the pull request what stops misuse.
- Never put keys, tokens or private documents in code, tests or issues.

## Where things are

[How it works](docs/how-it-works.md) shows how these connect.

| File | What it does |
|---|---|
| `loop.py`, `run_worker.py`, `review.py` | The task run: worker, review, gate, final verdict; the watcher |
| `plan.py`, `ask.py` | Goal to task files; questions such as investigations |
| `harness.py` | How OpenCode, Claude Code and Codex are started, limited and read |
| `gate.py`, `finish.py` | File, secret and check rules; the commit |
| `leftovers.py` | Stops and names programs a worker leaves running |
| `taskfile.py` | Reads and updates task files |
| `dashboard.py`, `dashboard.html`, `timeline.py`, `adapters/` | The live view: server, page and the home screen's lines; the adapters read Claude Code and OpenCode sessions |
| `usage.py`, `prices.json` | Tokens, what was paid and the list price |
| `hosts.py`, `open_pr.py` | GitHub and Azure DevOps |
| `changes.py` | The dashboard's Changes page: what a finished change holds, and merging it on this computer |
| `projects.py` | Adding a project: the folder window, and git with a first commit where there is none |
| `config.py`, `models.json`, `extras.py` | Settings; built-in models and tiers; skills and knowledge |
| `decisions.py` | What the final review may settle itself, and what it must ask the user |
| `settings.py`, `yamledit.py`, `finder.py` | The dashboard's Settings page: what can be changed, and saving it with the comments kept; the search for skills and documents |
| `mcp_tools.py`, `own_servers.py` | Lists the tools of the MCP servers in the settings; reads the servers you set up in OpenCode or Claude Code |
| `learn.py` | Suggests rules from earlier sessions |
| `agentops.py`, `install.py`, `setup_opencode.py`, `autostart.ps1` | Setup, `doctor` and `connect` |
| `templates/`, `claude/`, `opencode/` | Worker limits and prompts; the Claude Code skill; the OpenCode agent and plugin |

By contributing you agree that your work is under the MIT licence.
