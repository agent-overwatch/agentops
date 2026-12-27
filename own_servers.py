"""Tool servers you already set up in OpenCode or Claude Code, for `mcp_servers: {name: {from: opencode}}`.

They stay described in one place: AgentOps keeps only the name and which tools are allowed, and reads the rest, keys included,
at the moment a server is started. `listing` is what the dashboard may see: names, never a command, an address or a key."""
import json
import os
import re

CLAUDE = os.path.join(os.path.expanduser("~"), ".claude.json")
OPENCODE = os.path.join(os.path.expanduser("~"), ".config", "opencode")
SOURCES = {"opencode": "OpenCode", "claude-code": "Claude Code"}
_READ = {}                                      # file -> ((time, size), servers)


def _jsonc(text):
    """JSON with comments and trailing commas, as OpenCode takes it; what stands inside a string is left alone."""
    keep = lambda pattern, text: re.sub(r'("(?:\\.|[^"\\])*")|' + pattern, lambda m: m[1] or "", text, flags=re.S)
    return json.loads(keep(r",(?=\s*[}\]])", keep(r"//[^\n]*|/\*.*?\*/", text)))


def _servers(path, key):
    """The servers in one settings file; {} when it is missing or can't be read. Read again only when it changed."""
    try:
        now = os.stat(path)
        stamp = now.st_mtime_ns, now.st_size
        if _READ.get(path, (None,))[0] != stamp:
            try:
                with open(path, encoding="utf-8-sig") as f:
                    found = _jsonc(f.read()).get(key)
            except (ValueError, AttributeError):
                found = None
            _READ[path] = stamp, {str(k): v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}
        return _READ[path][1]
    except OSError:
        return {}


def _all():
    """(name for the settings, source, entry as it is kept there)"""
    simple = lambda name: re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    for file in ("opencode.json", "opencode.jsonc"):
        for name, entry in _servers(os.path.join(OPENCODE, file), "mcp").items():
            yield simple(name), "opencode", entry
    for name, entry in _servers(CLAUDE, "mcpServers").items():
        yield simple(name), "claude-code", entry


def _kind(entry):
    return "remote" if entry.get("url") else "local"


def listing():
    out = {}
    for name, source, entry in _all():
        if name:
            out.setdefault((name, source), {"name": name, "source": source, "kind": _kind(entry)})
    return list(out.values())


def _fill(value):
    """${NAME}, ${NAME:-otherwise} and {env:NAME} stand for the user's environment, in both programs."""
    if isinstance(value, dict):
        return {k: _fill(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v) for v in value]
    if not isinstance(value, str):
        return value
    value = re.sub(r"\{env:(\w+)\}", lambda m: os.environ.get(m[1], ""), value)
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: os.environ.get(m[1]) or m[2] or "", value)


def entry(source, name):
    """One server as OpenCode's settings describe it, or None when it is not there (any more)."""
    found = next((e for n, s, e in _all() if (n, s) == (name, source)), None)
    if found is None:
        return None
    if _kind(found) == "remote":
        out = {"type": "remote", "url": found["url"], "headers": found.get("headers")}
    elif source == "opencode":
        out = {"type": "local", "command": found.get("command"), "environment": found.get("environment")}
    else:
        out = {"type": "local", "command": [found.get("command"), *(found.get("args") or [])], "environment": found.get("env")}
    return _fill({k: v for k, v in out.items() if v})
