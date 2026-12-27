"""Tool servers that are already set up in OpenCode or Claude Code, used by AgentOps without describing them again."""
import json
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import dashboard  # noqa: E402
import mcp_tools  # noqa: E402
import own_servers  # noqa: E402

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_mcp.py")


@pytest.fixture
def home(tmp_path, monkeypatch):
    claude, code = tmp_path / ".claude.json", tmp_path / "opencode"
    code.mkdir()
    claude.write_text(json.dumps({"mcpServers": {
        "Issue_Tracker": {"type": "stdio", "command": sys.executable, "args": [FAKE], "env": {"KEY": "s3cret", "PLACE": "${PLACE:-home}"}},
        "web": {"type": "http", "url": "https://example.test/mcp", "headers": {"Authorization": "Bearer s3cret"}}, "odd": "x"}}))
    (code / "opencode.jsonc").write_text('{\n  // mine\n  "mcp": {"docs": {"type": "local", "command": ["docs", "https://x.test/a"], "environment": {"KEY": "{env:DOCS_KEY}"},},\n'
                                         '  "off": {"type": "local", "command": ["x"], "enabled": false}}\n}\n')
    monkeypatch.setattr(own_servers, "CLAUDE", str(claude))
    monkeypatch.setattr(own_servers, "OPENCODE", str(code))
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.setattr(mcp_tools, "CACHE", str(tmp_path / ".agentops" / "mcp_tools.json"))
    monkeypatch.delenv(config.PROJECT, raising=False)
    (tmp_path / ".agentops").mkdir()
    (tmp_path / ".agentops/config.yaml").write_text("mcp_servers:\n  mine:\n    type: local\n    command: [x]\n    environment: {T: s3cret}\n")
    return tmp_path


def saved():
    with open(config.PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_what_is_there_is_listed_without_commands_or_keys(home):
    got = own_servers.listing()
    assert [(s["name"], s["source"], s["kind"]) for s in got] == [
        ("docs", "opencode", "local"), ("off", "opencode", "local"), ("issue-tracker", "claude-code", "local"), ("web", "claude-code", "remote")]
    assert "s3cret" not in str(got) and "command" not in str(got)


def test_a_server_is_read_where_it_is_kept_each_time(home, monkeypatch):
    monkeypatch.setenv("DOCS_KEY", "k")
    assert own_servers.entry("opencode", "docs") == {"type": "local", "command": ["docs", "https://x.test/a"], "environment": {"KEY": "k"}}
    assert own_servers.entry("claude-code", "issue-tracker") == {
        "type": "local", "command": [sys.executable, FAKE], "environment": {"KEY": "s3cret", "PLACE": "home"}}
    assert own_servers.entry("claude-code", "web")["type"] == "remote"
    assert own_servers.entry("claude-code", "nope") is None


def test_the_settings_name_it_and_never_hold_its_key(home):
    ok, message = dashboard.act("use_server", "issue-tracker", value="claude-code")
    assert ok, message
    assert saved()["mcp_servers"]["issue-tracker"] == {"from": "claude-code"}
    cfg = config.load()
    assert cfg["mcp_servers"]["issue-tracker"]["entry"]["environment"]["KEY"] == "s3cret"          # what starts it
    [_, server] = dashboard.mcp_tools.view(cfg)
    assert [(t["name"], t["allowed"]) for t in server["tools"]] == [("list_runs", False), ("delete_run", False)]
    assert "s3cret" not in open(config.PATH, encoding="utf-8").read().split("issue-tracker")[1] and "s3cret" not in json.dumps(server)


def test_only_what_you_tick_may_be_used(home):
    dashboard.act("use_server", "issue-tracker", value="claude-code")
    assert not dashboard.act("allow_tool", "issue-tracker", value="drop_all")[0]                   # it has no such tool
    assert not dashboard.act("allow_tool", "issue-tracker", value="*")[0]
    assert dashboard.act("allow_tool", "issue-tracker", value="list_runs")[0]
    assert saved()["mcp_servers"]["issue-tracker"] == {"from": "claude-code", "allow": ["list_runs"]}
    assert dashboard.act("setting", "task_types.investigation.tools", value=["issue-tracker"])[0]
    servers, allowed = config.mcp_for(config.load(), "investigation")
    assert list(servers) == ["issue-tracker"] and allowed == ["issue-tracker_list_runs"]
    assert not dashboard.act("drop_server", "issue-tracker")[0]                                    # investigations use it
    assert dashboard.act("setting", "task_types.investigation.tools", value=None)[0]
    assert dashboard.act("allow_tool", "issue-tracker", value="list_runs")[0] and "allow" not in saved()["mcp_servers"]["issue-tracker"]
    assert dashboard.act("drop_server", "issue-tracker")[0] and list(saved()["mcp_servers"]) == ["mine"]


def test_a_server_written_by_hand_is_not_changed_from_the_page(home):
    before = saved()
    assert not dashboard.act("drop_server", "mine")[0] and not dashboard.act("use_server", "mine", value="opencode")[0]
    assert not dashboard.act("use_server", "web", value="claude-code")[0]                          # remote: its tools can't be listed yet
    assert not dashboard.act("use_server", "docs", value="elsewhere")[0]
    assert saved() == before


def test_a_tool_allowed_by_a_pattern_is_changed_in_the_file(home):
    dashboard.act("use_server", "issue-tracker", value="claude-code")
    path = home / ".agentops/config.yaml"
    path.write_text(path.read_text().replace("from: claude-code", "from: claude-code\n    allow: ['list_*']"))
    ok, message = dashboard.act("allow_tool", "issue-tracker", value="list_runs")
    assert not ok and "list_*" in message


def test_a_server_that_is_gone_is_said_and_stops_nothing(home):
    dashboard.act("use_server", "issue-tracker", value="claude-code")
    dashboard.act("allow_tool", "issue-tracker", value="list_runs")
    dashboard.act("setting", "task_types.investigation.tools", value=["issue-tracker"])
    (home / ".claude.json").write_text("{}")
    cfg = config.load()
    assert any("issue-tracker" in w and "Claude Code" in w for w in cfg["warnings"]) and config.mcp_for(cfg, "investigation") == ({}, [])
    (home / ".claude.json").write_text("not json: s3cret")
    assert own_servers.listing()[0]["name"] == "docs" and "s3cret" not in str(config.load()["warnings"])


def test_from_must_be_a_place_we_know(home):
    (home / ".agentops/config.yaml").write_text("mcp_servers:\n  a: {from: cursor}\n")
    with pytest.raises(ValueError, match="opencode or claude-code"):
        config.load()
    (home / ".agentops/config.yaml").write_text("mcp_servers:\n  a: {from: opencode, command: [x]}\n")
    with pytest.raises(ValueError, match="only takes"):
        config.load()
