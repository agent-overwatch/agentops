"""The tools list is read from a real stdio server; the cache must never hold its environment."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import mcp_tools  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_mcp.py")

# A one-line stdio server that reports the two environment values it was started with.
ENV_SERVER = """
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), flush=True)
    elif msg.get("method") == "tools/list":
        desc = "parent=" + os.environ.get("AZURE_DEVOPS_EXT_PAT", "-") + ";entry=" + os.environ.get("ADO_TOKEN", "-")
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "env", "description": desc}]}}), flush=True)
"""

# A stdio server that says @NOISE@ before every real reply.
NOISY_SERVER = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        print("@NOISE@", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), flush=True)
    elif msg.get("method") == "tools/list":
        print("@NOISE@", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "ok", "description": ""}]}}), flush=True)
"""


def entry(**more):
    return dict({"type": "local", "command": [sys.executable, FAKE]}, **more)


def test_list_tools_follows_the_cursor():
    tools = mcp_tools.list_tools(entry(), timeout=30)
    assert [t["name"] for t in tools] == ["list_runs", "delete_run"]
    assert tools[0]["description"] == "List runs"


def test_view_marks_allowed_tools_at_view_time(tmp_path):
    cfg = {"mcp_servers": {"fake": {"entry": entry(), "allow": ["list_*"]}}}
    path = str(tmp_path / "tools.json")
    mcp_tools.refresh(cfg, path=path)
    [server] = mcp_tools.view(cfg, path=path)
    assert server["error"] == "" and server["at"]
    assert {t["name"]: t["allowed"] for t in server["tools"]} == {"list_runs": True, "delete_run": False}


def test_a_missing_command_is_a_short_error(tmp_path):
    cfg = {"mcp_servers": {"gone": {"entry": {"type": "local", "command": ["no-such-mcp-server-xyz"]}, "allow": []}}}
    path = str(tmp_path / "tools.json")
    mcp_tools.refresh(cfg, path=path)
    [server] = mcp_tools.view(cfg, path=path)
    assert server["error"] and server["tools"] == []


def test_a_silent_server_times_out():
    with pytest.raises(ValueError):
        mcp_tools.list_tools({"type": "local", "command": [sys.executable, "-c", "import time; time.sleep(60)"]},
                             timeout=1)


def test_the_cache_never_holds_the_environment(tmp_path):
    cfg = {"mcp_servers": {"fake": {"entry": entry(environment={"TOKEN": "s3cret-value"}), "allow": ["list_runs"]}}}
    path = tmp_path / "tools.json"
    mcp_tools.refresh(cfg, path=str(path))
    assert "s3cret-value" not in path.read_text(encoding="utf-8")


def test_a_server_never_listed_says_how(tmp_path):
    cfg = {"mcp_servers": {"ado": {"entry": entry(), "allow": []}}}
    [server] = mcp_tools.view(cfg, path=str(tmp_path / "missing.json"))
    assert server["error"] == "not listed yet: run python mcp_tools.py list"


def test_remote_servers_say_they_are_not_supported(tmp_path):
    cfg = {"mcp_servers": {"web": {"entry": {"type": "remote", "url": "https://example.test"}, "allow": []}}}
    path = str(tmp_path / "tools.json")
    mcp_tools.refresh(cfg, path=path)
    [server] = mcp_tools.view(cfg, path=path)
    assert server["error"] == "listing remote servers is not supported yet"


def test_dashboard_shows_tools_and_escapes_descriptions(tmp_path, monkeypatch):
    assert "esc(t.description)" in dashboard.PAGE and 'id="tools"' in dashboard.PAGE
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(dashboard.claude_code, "CLAUDE", str(tmp_path / "claude"))
    assert dashboard.state()["mcp"] == []


def test_dashboard_says_one_server_and_one_tool():
    assert "n === 1 ? '' : 's'" in dashboard.PAGE
    assert "plural(list.length, 'server')" in dashboard.PAGE
    assert "plural(count, 'tool')" in dashboard.PAGE


def test_list_tools_drops_credentials_from_the_parent_environment(monkeypatch):
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "leak-me")
    monkeypatch.setenv("GH_TOKEN", "leak-me-too")
    [tool] = mcp_tools.list_tools(
        {"type": "local", "command": [sys.executable, "-c", ENV_SERVER], "environment": {"ADO_TOKEN": "read-only"}},
        timeout=30)
    assert "leak-me" not in tool["description"] and "leak-me-too" not in tool["description"]
    assert "entry=read-only" in tool["description"]


@pytest.mark.parametrize("noise", ["[1]", "null"])
def test_unexpected_json_from_a_server_is_ignored(noise):
    command = [sys.executable, "-c", NOISY_SERVER.replace("@NOISE@", noise)]
    assert [t["name"] for t in mcp_tools.list_tools({"type": "local", "command": command}, timeout=30)] == ["ok"]


@pytest.mark.skipif(os.name != "nt", reason="taskkill /T ends the whole tree on Windows")
def test_a_wrapped_server_tree_is_ended_on_timeout(tmp_path):
    marker = tmp_path / "alive.txt"
    grandchild = f"import time, pathlib; time.sleep(3); pathlib.Path(r'{marker}').write_text('alive')"
    wrapper = tmp_path / "wrapper.py"
    wrapper.write_text("import subprocess, sys, time\n"
                       f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
                       "time.sleep(60)\n", encoding="utf-8")
    with pytest.raises(ValueError):
        mcp_tools.list_tools({"type": "local", "command": [sys.executable, str(wrapper)]}, timeout=1)
    time.sleep(4)
    assert not marker.exists()

