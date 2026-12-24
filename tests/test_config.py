import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402


def load(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    return config.load()


def test_without_a_file_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    cfg = config.load()
    assert cfg["final"] == {"harness": "claude-code", "model": "opus"} and cfg["tiers"]["review"]


def test_roles_replace_the_built_in_models(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, "roles:\n  coder:\n    models: [github-copilot/gpt-6.2-sol]\n"
                                      "  final:\n    harness: opencode\n    models: [github-copilot/gpt-6.2-sol]\n")
    assert cfg["tiers"]["cheap"] == cfg["tiers"]["free"] == ["github-copilot/gpt-6.2-sol"]
    assert cfg["final"]["harness"] == "opencode"


@pytest.mark.parametrize("text", ["roles:\n  coder:\n    models: ['a & calc']\n",
                                  "roles:\n  coder:\n    harness: codex\n",
                                  "roles:\n  final:\n    harness: opencode\n"])
def test_bad_settings_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, text)


ADO = "mcp_servers:\n  ado:\n    type: local\n    command: [srv]\n    allow: [list_runs, 'get_*']\n"


def test_a_task_type_gets_only_allowed_tools(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, ADO + "task_types:\n  investigation:\n    tools: [ado]\n")
    mcp, allowed = config.mcp_for(cfg, "investigation")
    assert mcp == {"ado": {"type": "local", "command": ["srv"]}}
    assert allowed == ["ado_list_runs", "ado_get_*"]
    assert config.mcp_for(cfg, "support") == ({}, [])


def test_a_server_without_allow_gives_nothing(tmp_path, monkeypatch):
    text = "mcp_servers:\n  ado: {type: local, command: [srv]}\ntask_types:\n  investigation:\n    tools: [ado]\n"
    assert config.mcp_for(load(tmp_path, monkeypatch, text), "investigation") == ({}, [])


@pytest.mark.parametrize("text", [ADO.replace("list_runs, 'get_*'", "'*'"),
                                  ADO.replace("list_runs, 'get_*'", "'**'"),
                                  ADO.replace("  ado:", "  my_ado:"),
                                  "task_types:\n  investigation:\n    tools: [nope]\n"])
def test_bad_server_settings_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, text)


def test_repos_default_to_empty_and_bad_values_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    assert config.load()["repos"] == {}
    assert load(tmp_path, monkeypatch, "repos:\n  shop: C:/shop\n")["repos"] == {"shop": "C:/shop"}
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, "repos:\n  shop: 3\n")
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, "repos: [C:/shop]\n")
