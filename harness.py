"""The programs that can run a model: OpenCode, Claude Code and Codex. What differs between them is kept here: the
command line, the sign-in variables they need, and how to read what they print.

Every harness gets the same rules, from templates/opencode.json, or the run is refused:

              worker (may edit)                                    reader (reviews, plans, answers)
  opencode    templates/opencode.json                              read, glob and grep only
  claude-code file edits inside the worktree, a shell with the     Read, Glob and Grep only
              template's denied commands, no web, no MCP servers
  codex       its own sandbox: writes only inside the worktree     its read-only sandbox
              and not to .git, no network

Codex limits writing, not reading: it can read any file your account can. `python agentops.py doctor` says so."""
import json
import os
import shutil

import gate
import usage

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAM = {"opencode": "opencode", "claude-code": "claude", "codex": "codex"}
# the sign-in variables each program may see; gate.safe_env() takes the others out of a worker's environment
KEYS = {"opencode": ("OPENROUTER_", "OPENAI_API_KEY"), "claude-code": ("ANTHROPIC_", "CLAUDE_CODE_OAUTH_TOKEN"), "codex": ("CODEX_API_KEY", "OPENAI_API_KEY")}
READ_TOOLS = "Read,Grep,Glob"


def program(harness):
    exe = shutil.which(PROGRAM[harness])
    if not exe:
        raise RuntimeError(f"{PROGRAM[harness]} is not installed, and the settings use it")
    return exe


def folder(path):
    """The folder to run in. Claude Code refuses to work in one written with a short Windows name (ABCDEF~1)."""
    return os.path.realpath(path)


def env(harness):
    out = gate.safe_env()
    out.update({k: v for k, v in os.environ.items() if k.startswith(KEYS[harness])})
    return out


def denied_commands():
    """The shell commands a worker may not run, as OpenCode's template lists them."""
    with open(os.path.join(HERE, "templates", "opencode.json"), encoding="utf-8") as f:
        rules = json.load(f)["permission"]["bash"]
    return [pattern for pattern, rule in rules.items() if rule == "deny"]


def reader_rules(allowed=()):
    """OpenCode's permissions for a run that only reads. Started without --auto, so whatever is not allowed is refused."""
    return {"*": "deny", "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny"}, "glob": "allow", "grep": "allow",
            "list": "allow", **{name: "allow" for name in allowed}}       # after "*": the last match wins


def _claude(model, *rest):
    # local settings only: user settings load plugins, hooks and the skill list these runs do not need
    return [program("claude-code"), "-p", "--model", model, "--strict-mcp-config", "--setting-sources", "local",
            "--disable-slash-commands", "--no-session-persistence", *rest]


def _codex(model, folder, sandbox):
    return [program("codex"), "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
            "--sandbox", sandbox, "--model", model, "-C", folder, "-"]


def worker_command(harness, model, worktree):
    """The command for a run that edits files. The prompt goes to its standard input. (OpenCode: run_worker.py.)"""
    if harness == "codex":
        return _codex(model, worktree, "workspace-write")
    denied = ["WebFetch", "WebSearch", "Read(~/.agentops/**)", *(f"Bash({p})" for p in denied_commands())]
    # acceptEdits: edits inside the folder go through, anything that would ask (a path outside it) is refused
    return _claude(model, "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits",
                   "--tools", READ_TOOLS + ",Edit,Write,Bash", "--allowedTools", "Bash", "--disallowedTools", *denied)


def reader_command(harness, model, folder, live=False):
    """The command for a run that only reads. `live` prints every step as it happens, as a worker's run does."""
    if harness == "codex":
        return _codex(model, folder, "read-only")
    return _claude(model, "--output-format", *(("stream-json", "--verbose") if live else ("json",)), "--tools", READ_TOOLS)


def _step(tokens, read, write, hour=0, reason="stop"):
    return {"type": "step_finish", "part": {"type": "step-finish", "reason": reason, "cost": 0, "tokens": {
        "input": tokens.get("input_tokens") or 0, "output": tokens.get("output_tokens") or 0,
        "cache": {"read": read, "write": write, "write_1h": hour}}}}


def _said(text):
    return {"type": "text", "part": {"type": "text", "text": text}}


def _used(tool, given):
    return {"type": "tool_use", "part": {"type": "tool", "tool": tool, "state": {"input": given}}}


def _error(message):
    return {"type": "error", "error": {"data": {"message": str(message)}}}


def _claude_events(event):
    kind = event.get("type")
    if kind == "assistant":
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "text" and block.get("text"):
                yield _said(block["text"])
            elif block.get("type") == "tool_use":
                yield _used(str(block.get("name")).lower(), block.get("input") or {})
    elif kind == "result":
        tokens = event.get("usage") or {}
        yield _step(tokens, tokens.get("cache_read_input_tokens") or 0, *usage.cache_writes(tokens).values())
        if event.get("is_error"):
            yield _error(event.get("result") or event.get("subtype") or "Claude request failed")


def _codex_events(event):
    kind, item = event.get("type"), event.get("item") or {}
    if kind == "item.completed":
        if item.get("type") == "agent_message":
            yield _said(item.get("text") or "")
        elif item.get("type") == "command_execution":
            yield _used("bash", {"command": item.get("command")})
        elif item.get("type") == "file_change":
            for change in item.get("changes") or [{}]:
                yield _used("edit", {"filePath": change.get("path") or ""})
    elif kind == "turn.completed":
        tokens = dict(event.get("usage") or {})
        cached = tokens.get("cached_input_tokens") or 0         # Codex counts these inside input_tokens
        tokens["input_tokens"] = max((tokens.get("input_tokens") or 0) - cached, 0)
        yield _step(tokens, cached, 0)
    elif kind in ("turn.failed", "error"):
        yield _error((event.get("error") or {}).get("message") or event.get("message") or "Codex request failed")


def events(harness, line):
    """What one printed line says, as OpenCode events, so the logs and the dashboard read the same for all three."""
    try:
        event = json.loads(line)
    except ValueError:
        return []
    if not isinstance(event, dict):
        return []
    if harness == "opencode":
        return [event]
    return list((_claude_events if harness == "claude-code" else _codex_events)(event))
