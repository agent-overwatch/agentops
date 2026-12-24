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


def settings(tmp_path, monkeypatch, text):
    path = tmp_path / "c.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    return config.load


def test_a_role_can_run_on_any_harness(tmp_path, monkeypatch):
    cfg = settings(tmp_path, monkeypatch, """
roles:
  coder: {harness: claude-code, models: [haiku, "opencode-go/x", "codex:gpt-6.2"], tiers: {strong: [sonnet]}}
  reviewer: {models: [a/b, "claude-code:sonnet"]}
  final: {harness: codex, models: [gpt-6.2, "claude-code:opus"]}
""")()
    assert cfg["tiers"]["cheap"] == ["claude-code:haiku", "claude-code:opencode-go/x", "codex:gpt-6.2"]
    assert cfg["tiers"]["strong"] == ["claude-code:sonnet"] and cfg["tiers"]["review"] == ["a/b", "claude-code:sonnet"]
    assert cfg["final_models"] == ["codex:gpt-6.2", "claude-code:opus"] == cfg["planner"]
    assert cfg["final"] == {"harness": "codex", "model": "gpt-6.2"}
    assert cfg["helper_model"] == ""                 # nothing for OpenCode's own small jobs to use
    assert config.split_model("ollama/qwen3-coder:30b") == ("opencode", "ollama/qwen3-coder:30b")


@pytest.mark.parametrize("text, said", [
    ("roles: {coder: {harness: cursor, models: [x]}}", "must be one of"),
    ("roles: {coder: {harness: codex}}", "needs models"),
    ("roles: {coder: {models: ['codex:x'], tools: {d: {type: local, command: [x]}}}}", "only work with OpenCode"),
    ("mcp_servers: {ado: {type: local, command: [x], allow: [a]}}\ntask_types: {investigation: {tools: [ado], models: ['claude-code:x']}}",
     "only OpenCode models keep to"),
    ("roles: {security: {kind: review}}", "needs instructions"),
    ("roles: {coder: {instructions: [x]}}", "must be text"),
    ("limits: {fix_rounds: 9}", "from 0 to 5"),
    ("limits: {stop_at_budget: 1}", "true or false"),
    ("limits: {openrouter_daily_usd: lots}", "must be a number"),
    ("repos: {a: {path: x, settings: {mcp_servers: {}}}}", "can only hold"),
    ("- a list", "must be a list of settings"),
])
def test_settings_that_cannot_work_are_refused(tmp_path, monkeypatch, text, said):
    with pytest.raises(ValueError, match=said):
        settings(tmp_path, monkeypatch, text)()


def test_a_misspelled_setting_is_pointed_out(tmp_path, monkeypatch):
    warnings = settings(tmp_path, monkeypatch, """
pull_request: auto
roles: {coder: {model: [a/b]}, revewer: {models: [a/b]}, security: {kind: review, instructions: Look for secrets.}}
limits: {fix_round: 1}
repos: {shop: {path: C:/shop, settings: {roles: {coder: {skill: [x]}}}}}
""")()["warnings"]
    text = "\n".join(warnings)
    for line in ("pull_request: did you mean pull_requests?", "roles.coder.model: did you mean models?",
                 "roles.revewer: did you mean reviewer?", "limits.fix_round: did you mean fix_rounds?",
                 "repos.shop.settings: unknown setting roles.coder.skill"):
        assert line in text
    assert len(warnings) == 5


def test_the_example_settings_have_no_unknown_names(tmp_path, monkeypatch):
    here = os.path.dirname(config.__file__)
    for name in ("config.example.yaml", "config.copilot.example.yaml"):
        monkeypatch.setattr(config, "PATH", os.path.join(here, name))
        assert config.load()["warnings"] == []


def test_a_project_can_have_settings_of_its_own(tmp_path, monkeypatch):
    shop = tmp_path / "shop"
    (shop / ".claude" / "worktrees" / "factory-x").mkdir(parents=True)
    load = settings(tmp_path, monkeypatch, f"""
roles: {{coder: {{models: [a/b], skills: [style]}}}}
repos:
  shop: {{path: '{shop.as_posix()}', settings: {{pull_requests: auto, roles: {{coder: {{models: [c/d]}}}}}}}}
""")
    assert load()["tiers"]["cheap"] == ["a/b"] and load()["pull_requests"] == "ask"
    assert config.use(str(shop / ".claude" / "worktrees" / "factory-x")) == "shop"
    cfg = load()
    assert cfg["tiers"]["cheap"] == ["c/d"] and cfg["pull_requests"] == "auto"
    assert cfg["extras"]["coder"]["skills"] == ["style"]             # what it does not say stays
    assert config.use(str(tmp_path / "shop-two")) is None and load()["tiers"]["cheap"] == ["a/b"]
