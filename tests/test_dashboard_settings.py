"""The Settings and Skills pages of the dashboard: what their buttons may do."""
import os
import re
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import dashboard  # noqa: E402
import extras  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(extras, "HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.delenv(config.PROJECT, raising=False)
    monkeypatch.delenv("AGENTOPS_DAILY_BUDGET", raising=False)
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(dashboard.claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a: {})
    monkeypatch.setattr(dashboard, "look_watcher", lambda: True)
    monkeypatch.setattr(dashboard, "FOUND", {"when": 0, "items": [], "missing": []})
    for name, says in (("debugging", "Find the cause of a bug"), ("invoice", "Write invoices")):
        folder = tmp_path / ".claude/skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {says}\n---\nBody\n", encoding="utf-8")
    (tmp_path / "shop").mkdir()
    (tmp_path / ".agentops").mkdir()
    (tmp_path / ".agentops/config.yaml").write_text(f"repos:\n  shop: {(tmp_path / 'shop').as_posix()}\nazure_devops:\n  token: s3cret\n",
                                                    encoding="utf-8")
    return tmp_path


def saved():
    with open(config.PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_a_setting_is_saved_and_put_back(home):
    ok, message = dashboard.act("setting", "limits.fix_rounds", value=4)
    assert ok and saved()["limits"] == {"fix_rounds": 4}
    assert dashboard.act("setting", "limits.fix_rounds", value=None)[0] and "limits" not in saved()
    assert dashboard.act("setting", "pull_requests", value="auto", repo="shop")[0]
    assert saved()["repos"]["shop"]["settings"] == {"pull_requests": "auto"}


def test_what_is_wrong_is_said_and_nothing_is_saved(home):
    before = saved()
    ok, message = dashboard.act("setting", "limits.fix_rounds", value=99)
    assert not ok and "from 0 to 5" in message
    assert not dashboard.act("setting", "azure_devops.token", value="x")[0]
    assert not dashboard.act("setting", "limits.fix_rounds", value=1, stamp="old")[0]
    assert not dashboard.act("setting", "limits.fix_rounds")[0]                        # no value is not "put it back"
    assert saved() == before


def test_repositories_from_the_page(home):
    (home / "blog").mkdir()
    git_in(home / "blog", "init"), git_in(home / "blog", "commit", "--allow-empty", "-m", "Start")
    assert dashboard.act("add_repo", "blog", value=str(home / "blog"))[0] and "blog" in saved()["repos"]
    assert dashboard.act("remove_repo", "blog")[0] and "blog" not in saved()["repos"]
    assert not dashboard.act("add_repo", "x", value=str(home / "missing"))[0]


def test_nothing_is_scanned_until_the_button_is_pressed(home):
    ok, got = dashboard.act("search", "", "bug")
    assert ok and got["when"] == 0 and got["items"] == []
    ok, got = dashboard.act("scan", "", "bug")
    assert ok and got["when"] and [i["name"] for i in got["items"]] == ["debugging"] and got["all"] == 2
    assert [i["name"] for i in dashboard.act("search", "", "")[1]["items"]] == ["debugging", "invoice"]


def test_only_what_the_scan_found_can_be_read_or_used(home):
    dashboard.act("scan", "", "")
    path = dashboard.act("search", "", "bug")[1]["items"][0]["path"]
    assert "Body" in dashboard.act("read_item", path)[1]["text"]
    assert not dashboard.act("read_item", str(home / ".agentops"))[0]
    assert not dashboard.act("use_item", str(home / ".agentops"), value="coder")[0]
    assert dashboard.act("use_item", path, value="coder")[0] and saved()["roles"]["coder"]["skills"] == ["debugging"]
    ok, message = dashboard.act("use_item", path, value="coder")
    assert not ok and "already" in message


def test_the_state_has_the_settings_and_the_limit_as_it_is_now(home):
    assert dashboard.act("setting", "limits.openrouter_daily_usd", value=7)[0]
    got = dashboard.read_state(24)
    assert got["budget"] == 7 and [s["name"] for s in got["settings"]["scopes"]] == ["", "shop"]
    assert "s3cret" not in repr(got)


def test_a_broken_file_is_shown_and_does_not_blank_the_board(home):
    (home / ".agentops/config.yaml").write_text("a: b: c\n", encoding="utf-8")
    got = dashboard.read_state(24)
    assert got["settings"] is None and "not valid YAML" in got["settings_error"] and got["budget"] > 0


def test_the_page_escapes_what_it_shows():
    page = dashboard.PAGE
    assert "/library" in page and "esc(i.description)" in page and "esc(i.name)" in page
    assert not re.search(r"\$\{i\.(name|description|source|path)\}", page)


def test_results_can_be_narrowed_to_one_place(home):
    docs = home / "shop/docs"
    docs.mkdir()
    (docs / "refunds.md").write_text("# Refunds\n", encoding="utf-8")
    got = dashboard.act("scan", "", "")[1]
    assert got["places"] == [["Your skills", 2], ["Documents", 1]]
    got = dashboard.act("search", "", "", value="Documents")[1]
    assert [i["name"] for i in got["items"]] == ["shop-docs"] and got["places"] == [["Your skills", 2], ["Documents", 1]]
    assert dashboard.act("search", "", "bug", value="Documents")[1]["places"] == [["Your skills", 1]]


def git_in(folder, *args):
    import subprocess
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                          capture_output=True, text=True, check=True).stdout


def test_a_folder_without_git_is_added_only_with_setting_it_up(home, monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "T"), monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    (home / "notes").mkdir()
    ok, got = dashboard.act("look_folder", "", value=str(home / "notes"))
    assert ok and got["state"] == "new" and got["todo"] == 0 and got["known"] == ""
    ok, message = dashboard.act("add_repo", "notes", value=str(home / "notes"))
    assert not ok and "git" in message and "notes" not in saved()["repos"]
    assert not dashboard.act("add_repo", "shop", value=str(home / "notes"), setup=True)[0]        # the name is taken
    assert not (home / "notes/.git").exists()
    assert dashboard.act("add_repo", "notes", value=str(home / "notes"), setup=True)[0]
    assert (home / "notes/.git").exists() and saved()["repos"]["notes"] == (home / "notes").as_posix()


def test_looking_at_a_folder_says_what_adding_it_starts(home):
    git_in(home / "shop", "init"), git_in(home / "shop", "commit", "--allow-empty", "-m", "Start")
    (home / "shop/tasks").mkdir()
    (home / "shop/tasks/a.md").write_text("---\ntitle: A\nstatus: todo\nallowed: x\n---\nDo\n")
    (home / "shop/tasks/b.md").write_text("---\ntitle: B\nstatus: planned\nallowed: x\n---\nDo\n")
    got = dashboard.act("look_folder", "", value=str(home / "shop"))[1]
    assert (got["state"], got["todo"], got["known"], got["name"]) == ("ready", 1, "shop", "shop-2")


def test_browse_gives_the_folder_that_was_picked(home, monkeypatch):
    monkeypatch.setattr(dashboard.projects, "pick", lambda start: "C:\\picked" if start == "C:/x" else "")
    assert dashboard.act("pick_folder", "", value="C:/x") == (True, {"path": "C:\\picked"})
    assert dashboard.act("pick_folder", "") == (True, {"path": ""})                # cancelled
