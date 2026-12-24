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


def test_repos_default_to_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    assert config.load()["repos"] == {}


def test_repos_short_form_means_tasks_under_the_repository(tmp_path, monkeypatch):
    repos = load(tmp_path, monkeypatch, "repos:\n  shop: C:/shop\n")["repos"]
    assert repos == {"shop": {"path": os.path.abspath("C:/shop"),
                              "tasks": os.path.join(os.path.abspath("C:/shop"), "tasks")}}


def test_repos_long_form_keeps_its_tasks_folder(tmp_path, monkeypatch):
    repos = load(tmp_path, monkeypatch, "repos:\n  shop:\n    path: C:/shop\n    tasks: C:/work/shop-tasks\n")["repos"]
    assert repos == {"shop": {"path": os.path.abspath("C:/shop"), "tasks": os.path.abspath("C:/work/shop-tasks")}}


def test_repos_long_form_without_tasks_uses_the_repository_tasks(tmp_path, monkeypatch):
    repos = load(tmp_path, monkeypatch, "repos:\n  shop:\n    path: C:/shop\n")["repos"]
    assert repos == {"shop": {"path": os.path.abspath("C:/shop"),
                              "tasks": os.path.join(os.path.abspath("C:/shop"), "tasks")}}


def test_repos_relative_paths_become_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repos = load(tmp_path, monkeypatch, "repos:\n  shop:\n    path: shop\n    tasks: ../tasks/shop\n")["repos"]
    assert repos["shop"] == {"path": str(tmp_path / "shop"), "tasks": str(tmp_path.parent / "tasks" / "shop")}


@pytest.mark.parametrize("text", [
    "repos:\n  3: C:/shop\n",                                          # a name that is not a string
    "repos: [C:/shop]\n",                                              # not a mapping
    "repos:\n  shop:\n    tasks: C:/t\n",                              # a mapping without a path
    "repos:\n  shop:\n    path: 3\n",                                  # a path that is not a string
    "repos:\n  shop:\n    path: C:/shop\n    tasks: 3\n",              # tasks that is not a string
    "repos:\n  shop:\n    path: C:/shop\n    branch: dev\n",           # an unknown key
    "repos:\n  one:\n    path: C:/one\n    tasks: C:/tasks\n"
    "  two:\n    path: C:/two\n    tasks: C:/tasks\n",                 # the same tasks folder twice
    "repos:\n  one:\n    path: C:/one\n    tasks: C:/tasks\n"
    "  two:\n    path: C:/two\n    tasks: C:/tasks/two\n",             # one tasks folder inside another
])
def test_bad_repos_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError, match="config.yaml"):
        load(tmp_path, monkeypatch, text)


def test_unblock_defaults_are_two_attempts_and_sonnet(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    cfg = config.load()
    assert (cfg["unblock_attempts"], cfg["unblock_model"]) == (2, "sonnet")
    cfg = load(tmp_path, monkeypatch, "unblock_attempts: 0\nunblock_model: haiku\n")
    assert (cfg["unblock_attempts"], cfg["unblock_model"]) == (0, "haiku")
    assert load(tmp_path, monkeypatch, "unblock_attempts: 3\n")["unblock_attempts"] == 3


def test_unblock_model_defaults_to_the_final_model_with_opencode(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch,
               "roles:\n  final:\n    harness: opencode\n    models: [github-copilot/gpt-6.2-sol]\n")
    assert cfg["unblock_model"] == "github-copilot/gpt-6.2-sol"


@pytest.mark.parametrize("text", ["unblock_attempts: 4\n", "unblock_attempts: -1\n", "unblock_attempts: 1.5\n",
                                  "unblock_attempts: two\n", "unblock_attempts: true\n",
                                  "unblock_model: ''\n", "unblock_model: 3\n"])
def test_bad_unblock_settings_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError, match="config.yaml"):
        load(tmp_path, monkeypatch, text)
