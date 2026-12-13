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

## What you leave to the user

- Signing in: `opencode auth login`, `gh auth login`, `az login`. Do not enter passwords or approve codes for them.
- Tokens: the user types an Azure DevOps token into `~/.agentops/config.yaml` themselves. Do not read, print or copy it.
- Do not replace an existing `~/.agentops/config.yaml`, and do not turn on `pull_requests: auto` unless asked.
- With Copilot only, do not add models from other providers: their prompts include the user's code and documents.

## Working on this code

`README.md` explains the parts. Tests: `python -m pytest -q tests`. Keep changes small and add a test for new logic.
