# AgentOps: notes for agents

## Setting it up (Windows, PowerShell)

Run these from the repository folder. Stop and tell the user when a step needs them.

1. Ask which models to use: **GitHub Copilot only** (usual at work) or the default (OpenRouter and Claude Code).
2. `python install.py --copilot` (drop `--copilot` for the default). It installs the Python requirement, adds the
   OpenCode agent and plugin, and creates `~/.agentops/config.yaml` if there is none. Ask whether OpenCode should
   start with the `agentops` agent; only then add `--default-agent`.
3. Act on each `TODO:` line it prints. Install missing tools only with the user's agreement. Re-check with
   `python install.py --check --copilot`.
4. Prove the sign-in with one real request: `opencode run -m github-copilot/gpt-6-luna "Reply OK"`. A "not licensed"
   error means the signed-in GitHub account has no Copilot seat.
5. `python -m pip install pytest` and `python -m pytest -q tests` should pass.

## MCP servers for investigation (only if the user wants them)

README.md, "MCP tools for investigation", shows the settings format.

1. Ask which MCP server to use, what it may reach and which of its tools are wanted. Do not pick or install one yourself.
2. Before connecting a work system, ask the user to confirm that the model provider for `task_types.investigation.models`
   and the review tier is one their company allows: tool results are sent to it.
3. Add the server under `mcp_servers` and name it in `task_types.investigation.tools`. Put a placeholder where the token
   goes and ask the user to type a read-only one in themselves.
4. Run `python mcp_tools.py list`. From its output, propose an `allow` list of tools that only read, by exact name, and
   add it once the user agrees. A tool's name or description does not prove it is read-only, so say when unsure.
5. Run the list again and show the user what is allowed and blocked. Do not call a tool that changes anything.

## What you leave to the user

- Signing in: `opencode auth login`, `gh auth login`, `az login`. Do not enter passwords or approve codes for them.
- Tokens: the user types an Azure DevOps token into `~/.agentops/config.yaml` themselves. Do not read, print or copy it. The same goes for MCP server tokens.
- Do not replace an existing `~/.agentops/config.yaml`, and do not turn on `pull_requests: auto` unless asked.
- With Copilot only, do not add models from other providers: their prompts include the user's code and documents.

## Working on this code

`README.md` explains the parts. Tests: `python -m pytest -q tests`. Keep changes small and add a test for new logic.
