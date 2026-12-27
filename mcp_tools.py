"""The tools each registered MCP server offers, cached for the dashboard: python mcp_tools.py list.

Nothing here reads a token back: the entry's `environment` starts the server and is never written to the cache.
"""
import datetime as dt
import fnmatch
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

import config
import gate

CACHE = os.path.join(os.path.expanduser("~"), ".agentops", "mcp_tools.json")
NOT_LISTED = "not listed yet: run python mcp_tools.py list"
REMOTE = "listing remote servers is not supported yet"
PROTOCOL = "2024-11-05"


def _pump(stream, lines):
    try:
        for line in stream:
            lines.put(line)
    except (OSError, ValueError):
        pass
    finally:
        lines.put(None)


def _send(proc, msg):
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()


def _read(lines, msg_id, deadline):
    """The reply with this id, or a short reason of our own. Anything else the server says is ignored."""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("the server did not answer in time")
        try:
            line = lines.get(timeout=left)
        except queue.Empty:
            raise ValueError("the server did not answer in time") from None
        if line is None:
            raise ValueError("the server stopped before it answered")
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("id") == msg_id:
            if "error" in msg:
                raise ValueError("the server returned an error")
            return msg.get("result") or {}


def list_tools(entry, timeout=60):
    """What an MCP server lists over stdio, as [{"name", "description"}]. Raises ValueError on any failure."""
    if (entry.get("type") or "local") == "remote":
        raise ValueError(REMOTE)
    command = entry.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
        raise ValueError("no command to start this server")
    exe = shutil.which(command[0])       # on Windows a .cmd server is only found by its full path
    if not exe:
        raise ValueError(f"command not found: {command[0]}")
    env = gate.safe_env()
    extra = entry.get("environment")
    if isinstance(extra, dict):
        env.update({str(k): str(v) for k, v in extra.items()})
    proc = None
    try:
        proc = subprocess.Popen([exe, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                bufsize=1, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = queue.Queue()
        threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True).start()
        deadline = time.monotonic() + timeout
        _send(proc, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "agentops", "version": "1"}}})
        _read(lines, 0, deadline)
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools, cursor, msg_id = [], None, 0
        while True:
            msg_id += 1
            _send(proc, {"jsonrpc": "2.0", "id": msg_id, "method": "tools/list",
                         "params": {"cursor": cursor} if cursor else {}})
            result = _read(lines, msg_id, deadline)
            tools += [{"name": str(t.get("name") or ""), "description": str(t.get("description") or "")}
                      for t in result.get("tools") or [] if isinstance(t, dict)]
            cursor = result.get("nextCursor")
            if not cursor:
                return tools
    finally:
        if proc is not None:            # a reader thread would keep an unkilled server alive
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True) if os.name == "nt" \
                else proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass


def _cached(path):
    try:
        with open(path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        return {}
    return cache if isinstance(cache, dict) else {}


def refresh(cfg, path=None, only=None):
    """Asks every registered server, or `only` one, for its tools and saves the result. No environment value is written."""
    path = path or CACHE
    servers = _cached(path) if only else {}
    for name, server in (cfg.get("mcp_servers") or {}).items():
        if only and name != only:
            continue
        at = dt.datetime.now().isoformat(timespec="seconds")
        try:
            tools = list_tools(server.get("entry") or {})
            servers[name] = {"error": "", "at": at, "tools": tools}
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            servers[name] = {"error": str(e) or "could not list its tools", "at": at, "tools": []}
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(servers, f, indent=2)


def view(cfg, path=None):
    """Every registered server and its cached tools; `allowed` is matched against the settings now."""
    cache, out = _cached(path or CACHE), []
    for name, server in (cfg.get("mcp_servers") or {}).items():
        record, source = cache.get(name), {"from": server["from"]} if server.get("from") else {}
        if server.get("gone"):
            out.append({"name": name, "error": "it is not set up there any more", "at": "", "tools": [], **source})
            continue
        if not isinstance(record, dict):
            out.append({"name": name, "error": NOT_LISTED, "at": "", "tools": [], **source})
            continue
        allow = server.get("allow") or []
        tools = [{"name": str(t.get("name") or ""), "description": str(t.get("description") or ""),
                  "allowed": any(fnmatch.fnmatchcase(str(t.get("name") or ""), pattern) for pattern in allow)}
                 for t in record.get("tools") or [] if isinstance(t, dict)]
        out.append({"name": name, "error": str(record.get("error") or ""), "at": str(record.get("at") or ""),
                    "tools": tools, **source})
    return out


def main():
    if sys.argv[1:] != ["list"]:
        sys.exit("usage: python mcp_tools.py list")
    cfg = config.load()
    refresh(cfg)
    for server in view(cfg):
        print(f"{server['name']}: {server['error']}" if server["error"] else f"{server['name']}:")
        for tool in server["tools"]:
            print(f"  {'allowed' if tool['allowed'] else '       '} {tool['name']} - {tool['description']}")


if __name__ == "__main__":
    main()
