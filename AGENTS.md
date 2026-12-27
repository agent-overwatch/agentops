# AgentOps: notes for agents

## Setting it up (Windows, PowerShell)

Run these from the repository folder. Stop and tell the user when a step needs them.

1. Ask which models to use: **GitHub Copilot only** (usual at work), OpenRouter with Claude Code, Claude Code
   for everything, or a local model.
2. `python -m pip install -r requirements.txt`, then `python agentops.py init --provider copilot` (or `openrouter`,
   `claude`, `local`). It writes `~/.agentops/config.yaml` unless there is one. Ask which projects to hand work to, and give each one
   as `--repo name=path` in that same command: once the file is there, `--repo` changes nothing. The user adds later ones on the
   dashboard's Settings page. A project needs git and one commit; that page can set up both. It needs no `tasks/` folder yet.
3. `python agentops.py connect all` hooks up Claude Code and OpenCode, whichever are installed. Ask the user before making OpenCode
   start with the agentops agent (`python setup_opencode.py --default`).
4. `python agentops.py doctor` (add `--copilot` for Copilot only). Act on each line starting with ✗, and tell the user about each
   line starting with !. Install missing tools only with the user's agreement.
5. Prove the sign-in with one real request, such as `opencode run -m github-copilot/gpt-6-luna "Reply OK"`. A "not licensed"
   error means the signed-in GitHub account has no Copilot seat.
6. `python -m pip install pytest` and `python -m pytest -q tests` should pass.
7. Start it: nothing runs until the watcher does. Ask the user first, as this also starts both at every Windows sign-in:
   `powershell -ExecutionPolicy Bypass -File .\autostart.ps1`. It should end with `page status: 200`. If they do not want that, ask
   them to run `python dashboard.py` and `python loop.py --watch`, each in a terminal of its own that stays open.
8. Tell the user what to do next: with OpenCode, close it, open it again in their project and switch to the `agentops` agent
   (Tab); with Claude Code, start a new session there and ask it to hand the work to AgentOps. The dashboard is at http://127.0.0.1:8777.

## MCP servers for investigation (only if the user wants them)

docs/configuration.md, "MCP tools for investigation", shows the settings format.

1. Ask which MCP server to use, what it may reach and which of its tools are wanted. Do not pick or install one yourself.
2. Before connecting a work system, ask the user to confirm that the model provider for `task_types.investigation.models`
   and the review tier is one their company allows: tool results are sent to it.
3. If it is set up in OpenCode or Claude Code already, `from: opencode` or `from: claude-code` is enough under
   `mcp_servers`; check with the user that its login can only read. Otherwise describe the server there, with a placeholder
   where the token goes, and ask the user to type a read-only one in themselves. Name it in `task_types.investigation.tools`.
4. Run `python mcp_tools.py list`. From its output, propose an `allow` list of tools that only read, by exact name, and
   add it once the user agrees. A tool's name or description does not prove it is read-only, so say when unsure.
5. Run the list again and show the user what is allowed and blocked. Do not call a tool that changes anything.

## What you leave to the user

- Signing in: `opencode auth login`, `gh auth login`, `az login`. Do not enter passwords or approve codes for them.
- Tokens: the user types an Azure DevOps token into `~/.agentops/config.yaml` themselves. Do not read, print or copy it. The same goes for MCP server tokens.
- Do not replace an existing `~/.agentops/config.yaml`, and do not turn on `pull_requests: auto` unless asked.
- With Copilot only, do not add models from other providers: their prompts include the user's code and documents. Keep the
  `providers: [github-copilot]` line, which refuses them. `doctor --copilot` asks for it in an older settings file.

## Working on this code

`docs/how-it-works.md` shows how the parts connect, and `CONTRIBUTING.md` lists what each file does. Before a pull request,
`python -m pip install ruff`, then `python -m ruff check --select F .` and `python -m pytest -q tests`: GitHub runs both, on
Python 3.11 and 3.13, without Claude Code, OpenCode or Codex installed. Keep changes small, add a test for new logic, and
update the document that describes what you changed.

## Handing off tasks, including voice requests

A session hands coding to AgentOps by writing the task file in the target repository's `tasks/` folder with
`status: todo` and `from` set to its session id. It does not run `loop.py` itself: the watcher (`python loop.py --watch`)
picks the file up and marks it `done` or `blocked`.

One task is the normal answer. Use several only for coding pieces with separate files and a check each, or for independent
questions (`type: investigation`); `python plan.py --repo PATH --goal-file FILE` makes and checks such a plan. Show the user
the plan before starting it: its `checks` run on their computer.

Start each independent worker task in a fresh session. Write a concise brief with the goal,
target checkout and branch, relevant files, constraints, and acceptance checks. Include only
prior decisions necessary for this task. Leave out conversation transcripts, full earlier
specs and raw logs by default. Refer to specific files or sections for additional detail.
For retries, pass the unresolved findings and relevant failure excerpts. For review, supply
the brief, relevant changes and check results. Preserve the user's scope and safety constraints.
