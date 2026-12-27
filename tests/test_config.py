import json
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


def test_tasks_per_day_defaults_to_no_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    assert config.load()["limits"]["tasks_per_day"] == 0
    assert load(tmp_path, monkeypatch, "limits: {tasks_per_day: 25}\n")["limits"]["tasks_per_day"] == 25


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
    ("limits: {tasks_per_day: 1001}", "from 0 to 1000"),
    ("limits: {tasks_per_day: -1}", "from 0 to 1000"),
    ("limits: {tasks_per_day: 1.5}", "whole number"),
    ("limits: {tasks_per_day: true}", "whole number"),
    ("limits: {stop_at_budget: 1}", "true or false"),
    ("limits: {openrouter_daily_usd: lots}", "must be a number"),
    ("repos: {a: {path: x, settings: {mcp_servers: {}}}}", "can only hold"),
    ("repos: {a: {path: x, settings: {limits: {tasks_per_day: 5}}}}", "can only hold"),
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


def rows_for(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    return config.settings_rows()


def by_name(rows):
    return {r["setting"]: r for r in rows}


def test_settings_rows_without_a_file_are_all_built_in(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    out = config.settings_rows()
    assert out["file"] == str(tmp_path / "none.yaml") and out["repos"] == []
    assert out["general"] and {r["source"] for r in out["general"]} == {"built in"}
    rows = by_name(out["general"])
    assert rows["roles.coder.tiers.cheap"]["source"] == "built in" and rows["roles.coder.tiers.cheap"]["value"]
    assert rows["roles.final.models"]["value"] == "claude-code:opus"
    assert rows["roles.learner.models"]["value"] == ""
    assert rows["pull_requests"]["value"] == "ask"
    assert rows["roles.coder.ponytail"]["value"] == "true"
    assert {name for name in rows if name.startswith("limits.")} == {
        "limits.openrouter_daily_usd", "limits.stop_at_budget", "limits.tasks_per_day", "limits.fix_rounds",
        "limits.worker_minutes", "limits.stall_seconds"}


def test_settings_rows_say_where_each_setting_comes_from(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  coder:
    models: [a/b]
pull_requests: auto
limits: {tasks_per_day: 25}
""")
    rows = by_name(out["general"])
    assert rows["roles.coder.tiers.cheap"] == {
        "setting": "roles.coder.tiers.cheap", "value": "a/b", "source": "your settings"}
    assert rows["roles.coder.tiers.local"]["source"] == "built in"
    assert rows["pull_requests"] == {"setting": "pull_requests", "value": "auto", "source": "your settings"}
    assert rows["limits.tasks_per_day"] == {
        "setting": "limits.tasks_per_day", "value": "25", "source": "your settings"}
    assert rows["limits.fix_rounds"]["source"] == "built in"


def test_a_repository_shows_only_what_differs_from_the_general_settings(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  coder:
    models: [a/b]
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        coder:
          models: [c/d]
  plain:
    path: C:/plain
""")
    assert by_name(out["general"])["roles.coder.tiers.cheap"]["value"] == "a/b"
    repos = {r["name"]: r for r in out["repos"]}
    shop = repos["shop"]
    assert shop["differs"] is True
    assert shop["rows"][:2] == [
        {"setting": "path", "value": os.path.abspath("C:/shop"), "source": "your settings"},
        {"setting": "tasks", "value": os.path.join(os.path.abspath("C:/shop"), "tasks"), "source": "your settings"}]
    rows = by_name(shop["rows"])
    assert rows["roles.coder.tiers.cheap"] == {
        "setting": "roles.coder.tiers.cheap", "value": "c/d", "source": "this repository"}
    assert rows["task_types.support.models"]["value"] == "c/d"        # follows the cheap tier
    assert rows["task_types.support.models"]["source"] == "this repository"
    assert "roles.final.models" not in rows and "pull_requests" not in rows   # same as the general ones
    assert repos["plain"]["differs"] is False
    assert [r["setting"] for r in repos["plain"]["rows"]] == ["path", "tasks"]


def test_a_derived_setting_takes_the_source_of_the_setting_it_follows(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  final:
    models: [sonnet]
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        final:
          models: [haiku]
""")
    rows = by_name(out["general"])
    assert rows["roles.final.models"] == {
        "setting": "roles.final.models", "value": "claude-code:sonnet", "source": "your settings"}
    assert rows["roles.planner.models"] == {
        "setting": "roles.planner.models", "value": "claude-code:sonnet", "source": "your settings"}
    shop = by_name(out["repos"][0]["rows"])
    assert shop["roles.final.models"]["source"] == "this repository"
    assert shop["roles.planner.models"] == {
        "setting": "roles.planner.models", "value": "claude-code:haiku", "source": "this repository"}


def test_a_repository_that_changes_only_a_roles_harness_owns_the_model_rows(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  coder:
    models: [a/b]
  reviewer:
    models: [sonnet]
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        coder:
          harness: claude-code
        reviewer:
          harness: claude-code
""")
    shop = by_name(out["repos"][0]["rows"])
    assert shop["roles.coder.tiers.cheap"] == {
        "setting": "roles.coder.tiers.cheap", "value": "claude-code:a/b", "source": "this repository"}
    assert shop["roles.reviewer.models"]["source"] == "this repository"
    assert shop["roles.reviewer.models"]["value"] == "claude-code:sonnet"
    assert shop["task_types.support.models"]["source"] == "this repository"


def test_the_budget_row_names_the_variable_that_overrides_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    row = by_name(config.settings_rows()["general"])["limits.openrouter_daily_usd"]
    assert (row["value"], row["source"]) == ("2.5", "built in")
    rows_for(tmp_path, monkeypatch, "limits: {openrouter_daily_usd: 4}\n")
    row = by_name(config.settings_rows()["general"])["limits.openrouter_daily_usd"]
    assert (row["value"], row["source"]) == ("4.0", "your settings")
    monkeypatch.setenv("AGENTOPS_DAILY_BUDGET", "7.5")
    row = by_name(config.settings_rows()["general"])["limits.openrouter_daily_usd"]
    assert (row["value"], row["source"]) == ("7.5", "AGENTOPS_DAILY_BUDGET")


def test_a_review_model_set_through_the_coders_tiers_keeps_its_source(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  coder:
    tiers:
      review: [r/s]
  security: {kind: review, instructions: Look for secrets.}
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        coder:
          tiers:
            review: [t/u]
""")
    rows = by_name(out["general"])
    assert rows["roles.reviewer.models"] == {
        "setting": "roles.reviewer.models", "value": "r/s", "source": "your settings"}
    assert rows["roles.security.models"] == {
        "setting": "roles.security.models", "value": "r/s", "source": "your settings"}
    shop = by_name(out["repos"][0]["rows"])
    assert shop["roles.reviewer.models"] == {
        "setting": "roles.reviewer.models", "value": "t/u", "source": "this repository"}
    assert shop["roles.security.models"] == {
        "setting": "roles.security.models", "value": "t/u", "source": "this repository"}


def test_the_reviewer_stays_built_in_when_only_the_coders_harness_is_set(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  coder:
    harness: claude-code
    models: [a/b]
""")
    assert by_name(out["general"])["roles.reviewer.models"]["source"] == "built in"


def test_the_reviewer_models_beat_a_repositorys_review_tier(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
roles:
  reviewer:
    models: [x/y]
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        coder:
          tiers:
            review: [z/w]
""")
    shop = by_name(out["repos"][0]["rows"])
    assert "roles.reviewer.models" not in shop           # the general reviewer.models wins, so nothing differs


def test_settings_rows_show_only_the_listed_settings_and_no_secrets(tmp_path, monkeypatch):
    out = rows_for(tmp_path, monkeypatch, """
azure_devops: {token: secret-ado-token}
knowledge_bases: {docs: C:/docs/index.md}
mcp_servers:
  ado:
    type: local
    command: [srv]
    environment: {ADO_KEY: secret-mcp-key}
    allow: [list_runs]
roles:
  coder:
    models: [a/b]
    tools:
      docs:
        type: local
        command: [docs]
        environment: {DOCS_KEY: secret-tools-key}
  security: {kind: review, instructions: Look for secrets., models: [c/d]}
task_types:
  support: {models: [e/f]}
repos:
  shop:
    path: C:/shop
    settings:
      roles:
        coder:
          models: [g/h]
""")
    cfg = config.load("")
    expected = ({f"roles.coder.tiers.{t}" for t in cfg["tiers"] if t != "review"} |
                {"roles.reviewer.models", "roles.final.models", "roles.planner.models", "roles.learner.models",
                 "roles.security.models", "task_types.support.models", "task_types.investigation.models",
                 "roles.coder.ponytail", "roles.coder.escalate", "pull_requests", "unblock_attempts", "unblock_model",
                 "limits.openrouter_daily_usd", "limits.stop_at_budget", "limits.tasks_per_day", "limits.fix_rounds",
                 "limits.worker_minutes", "limits.stall_seconds", "timeline.waiting", "timeline.running", "questions"})
    assert {r["setting"] for r in out["general"]} == expected
    text = json.dumps(out)
    for secret in ("secret-ado-token", "secret-mcp-key", "secret-tools-key"):
        assert secret not in text


COPILOT_ONLY = """providers: [github-copilot]
roles:
  coder: {harness: opencode, models: [github-copilot/claude-haiku-5.5, github-copilot/gpt-6-luna]}
  reviewer: {harness: opencode, models: [github-copilot/gpt-6-luna]}
  final: {harness: opencode, models: [github-copilot/gpt-6.2-sol]}
"""


def test_providers_leaves_no_other_model_to_choose(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, COPILOT_ONLY)
    assert {config.provider_of(m) for _, m, _ in config.reachable(cfg)} == {"github-copilot"}
    assert "b-glm" not in cfg["tiers"] and "local" not in cfg["tiers"] and cfg["tiers"]["strong"]
    assert cfg["helper_model"] == "github-copilot/gpt-6-luna"


@pytest.mark.parametrize("more, said", [
    ("  planner: {models: [openrouter/z-ai/glm-5.4]}\n", "roles.planner.models (openrouter/z-ai/glm-5.4)"),
    ("  learner: {models: [ollama/qwen3]}\n", "roles.learner.models (ollama/qwen3)"),
    ("  security: {kind: review, instructions: x, models: ['claude-code:opus']}\n", "roles.security.models (claude-code:opus)"),
    ("unblock_model: codex:gpt-6.2\n", "unblock_model (codex:gpt-6.2)"),
    ("task_types: {support: {models: [openrouter/a/b]}}\n", "task_types.support.models (openrouter/a/b)"),
])
def test_a_model_from_elsewhere_is_refused_by_name(tmp_path, monkeypatch, more, said):
    with pytest.raises(ValueError) as wrong:
        load(tmp_path, monkeypatch, COPILOT_ONLY + more)
    assert said in str(wrong.value) and "github-copilot" in str(wrong.value)


def test_a_tier_the_user_names_is_refused_not_dropped(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="roles.coder.tiers.hard"):
        load(tmp_path, monkeypatch, COPILOT_ONLY.replace("gpt-6-luna]}\n  rev", "gpt-6-luna], tiers: {hard: [openrouter/a/b]}}\n  rev"))


def test_a_role_left_on_its_built_in_model_has_to_be_set(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match=r"roles\.final\.models \(claude-code:opus\)"):
        load(tmp_path, monkeypatch, "providers: [openrouter]\n")


def test_a_switched_off_diagnosis_needs_no_model(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, COPILOT_ONLY + "unblock_attempts: 0\nunblock_model: sonnet\n")
    assert not [s for s, _, _ in config.reachable(cfg) if s == "unblock_model"]


def test_a_project_can_narrow_the_providers_but_not_widen_them(tmp_path, monkeypatch):
    shop = "repos:\n  shop:\n    path: C:/shop\n    settings: {providers: [%s]}\n"
    text = COPILOT_ONLY.replace("[github-copilot]", "[github-copilot, openrouter]", 1)
    load(tmp_path, monkeypatch, text + shop % "github-copilot")
    assert "b-glm" in config.load("")["tiers"] and "b-glm" not in config.load("shop")["tiers"]
    load(tmp_path, monkeypatch, COPILOT_ONLY + shop % "openrouter")
    with pytest.raises(ValueError, match="shop.*openrouter"):
        config.load("shop")


@pytest.mark.parametrize("text", ["providers: openrouter\n", "providers: []\n", "providers: ['a b']\n", "providers: [a/b]\n"])
def test_providers_must_be_names(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError, match="providers"):
        load(tmp_path, monkeypatch, text)


def test_a_model_outside_the_providers_does_not_start(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, COPILOT_ONLY)
    config.check_provider(cfg, "github-copilot/anything")
    with pytest.raises(RuntimeError, match="openrouter"):
        config.check_provider(cfg, "openrouter/z-ai/glm-5.4")
    config.check_provider(config.load("", text=""), "openrouter/z-ai/glm-5.4")          # no list: everything may run
