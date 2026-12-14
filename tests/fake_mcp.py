"""A tiny stdio MCP server for the tests: initialize, then tools/list in two pages."""
import json
import sys

TOOLS = [{"name": "list_runs", "description": "List runs"},
         {"name": "delete_run", "description": "Delete a run <b>"}]


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if msg.get("method") == "initialize":
        send({"jsonrpc": "2.0", "id": msg["id"], "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1"}}})
    elif msg.get("method") == "tools/list":
        if (msg.get("params") or {}).get("cursor") == "page2":
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [TOOLS[1]]}})
        else:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [TOOLS[0]], "nextCursor": "page2"}})
