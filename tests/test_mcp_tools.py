"""The tools list is read from a real stdio server; the cache must never hold its environment."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import mcp_tools  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_mcp.py")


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
