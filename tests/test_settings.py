"""Changing the settings file from the dashboard: only named settings, checked first, with the comments and a backup kept."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import settings  # noqa: E402

FILE = """# my settings
roles:
  coder:
    models:            # cheapest first
      - a/one
      - a/two
  final:
    harness: claude-code
    models: [opus]

azure_devops:
  token: s3cret-token
mcp_servers:
  docs: {type: local, command: [run-me], environment: {KEY: s3cret-key}}
limits:
  fix_rounds: 3        # patience
repos:
  shop: REPO/shop
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.delenv("AGENTOPS_DAILY_BUDGET", raising=False)
    monkeypatch.delenv(config.PROJECT, raising=False)
    (tmp_path / ".agentops").mkdir()
    for name in ("shop", "blog"):
        (tmp_path / name).mkdir()
    put(FILE.replace("REPO", tmp_path.as_posix()))
    return tmp_path


def put(text):
    with open(config.PATH, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def text():
    with open(config.PATH, encoding="utf-8", newline="") as f:
        return f.read()


def data():
    return yaml.safe_load(text())


def test_a_change_touches_one_line_and_keeps_the_comments(home):
    before = text()
    settings.change("limits.fix_rounds", 4)
    assert text() == before.replace("fix_rounds: 3 ", "fix_rounds: 4 ")
    settings.change("pull_requests", "auto")
    assert config.load()["pull_requests"] == "auto" and "# my settings" in text() and "# cheapest first" in text()


def test_windows_line_endings_stay(home):
    put(text().replace("\n", "\r\n"))
    settings.change("limits.fix_rounds", 4)
    assert text().count("\r\n") == text().count("\n") > 10


def test_every_save_keeps_a_copy_of_the_file_before_it(home):
    before = text()
    settings.change("limits.fix_rounds", 4)
    folder = os.path.join(os.path.dirname(config.PATH), "backups")
    [copy] = os.listdir(folder)
    with open(os.path.join(folder, copy), encoding="utf-8", newline="") as f:
        assert f.read() == before
    for number in range(settings.KEEP + 5):
        settings.change("limits.fix_rounds", number % 5)
    assert len(os.listdir(folder)) == settings.KEEP


def test_a_wrong_value_changes_nothing(home):
    before = text()
    for setting, value in (("limits.fix_rounds", 99), ("limits.fix_rounds", "3"), ("limits.stop_at_budget", "yes"),
                           ("pull_requests", "always"), ("roles.coder.models", []), ("roles.coder.models", ["a & calc"]),
                           ("unblock_model", "x & calc"), ("roles.coder.skills", "one")):
        with pytest.raises(ValueError) as caught:
            settings.change(setting, value)
        assert config.PATH not in str(caught.value)
    assert text() == before and not os.path.exists(os.path.join(os.path.dirname(config.PATH), "backups"))


def test_only_the_settings_on_the_page_can_be_changed(home):
    before = text()
    for setting in ("azure_devops.token", "mcp_servers.docs.command", "roles.coder.tools", "roles.coder.harness", "nonsense",
                    "repos.shop.path", "roles.final.instructions", ""):
        with pytest.raises(ValueError):
            settings.change(setting, "x")
    assert text() == before


def test_no_secret_reaches_the_page(home):
    shown = repr(settings.view())
    assert "s3cret" not in shown and "run-me" not in shown


def test_a_repository_gets_a_setting_of_its_own_and_goes_back_to_the_general_one(home):
    settings.change("pull_requests", "auto", repo="shop")
    assert data()["repos"]["shop"] == {"path": (home / "shop").as_posix(), "settings": {"pull_requests": "auto"}}
    assert (config.load("shop")["pull_requests"], config.load("")["pull_requests"]) == ("auto", "ask")
    row = {r["setting"]: r for r in settings.view()["scopes"][1]["rows"]}["pull_requests"]
    assert (row["value"], row["source"], row["set"]) == ("auto", "this repository", True)
    settings.change("pull_requests", None, repo="shop")
    assert config.load("shop")["pull_requests"] == "ask" and "settings" not in data()["repos"]["shop"]
    with pytest.raises(ValueError):
        settings.change("limits.fix_rounds", 1, repo="shop")            # limits are for the whole computer
    with pytest.raises(ValueError):
        settings.change("pull_requests", "auto", repo="nope")


def test_models_keep_their_harness(home):
    settings.change("roles.final.models", ["claude-code:sonnet", "openrouter/x/y"])
    assert data()["roles"]["final"] == {"harness": "claude-code", "models": ["sonnet", "opencode:openrouter/x/y"]}
    assert config.load()["final_models"] == ["claude-code:sonnet", "opencode:openrouter/x/y"]
    settings.change("roles.coder.tiers.strong", ["claude-code:opus"])
    assert config.load()["tiers"]["strong"] == ["claude-code:opus"] and config.load()["tiers"]["cheap"] == ["a/one", "a/two"]
    settings.change("roles.coder.tiers.strong", None)
    assert "tiers" not in data()["roles"]["coder"]
    settings.change("roles.final.models", None)
    assert "final" not in data()["roles"] and config.load()["final_models"] == ["claude-code:opus"]


def test_a_text_that_yaml_reads_as_something_else_stays_a_text(home):
    settings.change("unblock_model", "on")
    assert data()["unblock_model"] == "on"


def test_a_file_edited_meanwhile_is_not_overwritten(home):
    stamp = settings.view()["stamp"]
    put(text() + "# typed by hand\n")
    with pytest.raises(ValueError, match="changed"):
        settings.change("limits.fix_rounds", 1, stamp=stamp)
    settings.change("limits.fix_rounds", 1, stamp=settings.view()["stamp"])
    assert "# typed by hand" in text()


def test_the_first_change_makes_the_file(home):
    os.remove(config.PATH)
    settings.change("limits.fix_rounds", 1, stamp=settings.view()["stamp"])
    assert data() == {"limits": {"fix_rounds": 1}}


def test_repositories_are_added_and_removed(home):
    settings.add_repo("blog", str(home / "blog"))
    assert set(config.load()["repos"]) == {"shop", "blog"}
    for name, path in (("blog", str(home / "shop")), ("bad name!", str(home / "blog")), ("new", str(home / "missing")), ("new", "blog"),
                       ("again", str(home / "shop"))):
        with pytest.raises(ValueError):
            settings.add_repo(name, path)
    settings.remove_repo("shop")
    assert set(config.load()["repos"]) == {"blog"} and (home / "shop").is_dir()
    with pytest.raises(ValueError):
        settings.remove_repo("shop")


def test_the_page_gets_what_it_needs_to_edit_a_setting(home):
    rows = {r["setting"]: r for r in settings.view()["scopes"][0]["rows"]}
    assert rows["roles.coder.models"]["items"] == ["a/one", "a/two"] and rows["roles.coder.models"]["kind"] == "models"
    assert rows["roles.coder.tiers.cheap"]["set"] is False
    assert (rows["limits.fix_rounds"]["kind"], rows["limits.fix_rounds"]["low"], rows["limits.fix_rounds"]["high"]) == ("number", 0, 5)
    assert rows["pull_requests"]["options"] == ["ask", "auto"] and rows["limits.stop_at_budget"]["kind"] == "flag"
    assert rows["roles.coder.skills"]["kind"] == "names"
    assert "limits.fix_rounds" not in {r["setting"] for r in settings.view()["scopes"][1]["rows"]}


def test_a_broken_file_never_quotes_its_own_lines(home):
    put("azure_devops:\n  token: s3cret: token\n")
    for look in (settings.view, config.load):
        with pytest.raises(ValueError, match="not valid YAML.*line 2") as caught:
            look()
        assert "s3cret" not in str(caught.value)


def test_the_look_of_the_bars_is_a_setting_for_the_whole_computer(home):
    assert config.load()["timeline"] == {"waiting": "soft", "running": "glow"}
    rows = {r["setting"]: r for r in settings.view()["scopes"][0]["rows"]}
    assert rows["timeline.waiting"]["options"] == ["soft", "line", "fade", "outline", "stripes"]
    assert (rows["timeline.running"]["kind"], rows["timeline.running"]["options"]) == ("choice", ["glow", "stripes"])
    settings.change("timeline.waiting", "line")
    assert config.load()["timeline"] == {"waiting": "line", "running": "glow"} and data()["timeline"] == {"waiting": "line"}
    with pytest.raises(ValueError, match="timeline.waiting must be soft, line, fade, outline or stripes"):
        settings.change("timeline.waiting", "blink")
    assert "timeline.waiting" not in {r["setting"] for r in settings.view()["scopes"][1]["rows"]}


def test_how_much_it_asks_is_a_setting_also_for_one_repository(home):
    assert config.load()["questions"] == "important"
    settings.change("questions", "stuck")
    settings.change("questions", "all", "shop")
    assert config.load()["questions"] == "stuck" and config.load("shop")["questions"] == "all"
    row = next(r for r in settings.view()["scopes"][1]["rows"] if r["setting"] == "questions")
    assert (row["kind"], row["options"], row["value"]) == ("choice", ["all", "important", "stuck"], "all")
    with pytest.raises(ValueError, match="questions must be all, important or stuck"):
        settings.change("questions", "never")
