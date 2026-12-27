"""Finding skills and document folders on this computer, and putting one to use."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import extras  # noqa: E402
import finder  # noqa: E402


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def skill(path, name, says, body="Body"):
    write(path / name / "SKILL.md", f"---\nname: {name}\ndescription: {says}\n---\n{body}\n")


@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.setattr(extras, "HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.delenv(config.PROJECT, raising=False)
    skill(tmp_path / ".claude/skills", "systematic-debugging", "Find the cause of a bug before fixing it")
    skill(tmp_path / ".codex/plugins/cache/shop/1.0/skills", "invoice", "Write invoices for customers", "debugging is mentioned here")
    skill(tmp_path / ".codex/.tmp/plugins/shop/skills", "invoice", "Write invoices for customers", "debugging is mentioned here")
    skill(tmp_path / "shop/.claude/skills", "shop-style", "House style of the shop")
    skill(tmp_path / "shop/node_modules/x/skills", "hidden", "Not wanted")
    skill(tmp_path / "shop/.claude/worktrees/w/.claude/skills", "old", "A copy in a worktree")
    write(tmp_path / "shop/docs/refunds.md", "# Refunds and payments\n")
    write(tmp_path / "shop/docs/api/errors.md", "# Error codes\n")
    write(tmp_path / "shop/README.md", "# Shop\n")
    write(tmp_path / ".agentops/config.yaml", f"repos:\n  shop: {(tmp_path / 'shop').as_posix()}\n")
    return tmp_path


def names(items, kind=None):
    return [i["name"] for i in items if kind in (None, i["kind"])]


def test_a_scan_finds_skills_and_document_folders_once_each(pc):
    items = finder.scan(config.load())["items"]
    assert names(items, "skill") == ["systematic-debugging", "shop-style", "invoice"]           # yours, projects, plugins
    assert [i["source"] for i in items if i["kind"] == "skill"] == ["Your skills", "shop", "Plugins"]
    [invoice] = [i for i in items if i["name"] == "invoice"]
    assert invoice["copies"] == 2 and "body" not in invoice
    [docs] = [i for i in items if i["kind"] == "kb"]
    assert (docs["name"], docs["source"], docs["description"]) == ("shop-docs", "shop", "2 documents, such as Error codes, Refunds and payments")


def test_a_folder_of_yours_is_scanned_too_and_a_missing_one_is_named(pc):
    skill(pc / "elsewhere/deep", "extra", "Something else")
    write(pc / "elsewhere/notes/a.md", "# A\n")
    write(pc / "elsewhere/notes/b.md", "# B\n")
    cfg = dict(config.load(), skill_folders=[str(pc / "elsewhere"), str(pc / "gone")])
    got = finder.scan(cfg)
    assert "extra" in names(got["items"]) and "notes" in names(got["items"], "kb")
    assert got["missing"] == [str(pc / "gone")]


def test_search_ranks_by_what_the_words_mean_for_the_item(pc):
    items = finder.scan(config.load())["items"]
    assert names(finder.search(items, "debugging"))[:2] == ["systematic-debugging", "invoice"]       # a mention in the text counts least
    assert names(finder.search(items, "fix bugs"))[0] == "systematic-debugging"
    assert names(finder.search(items, "refund"))[0] == "shop-docs"
    assert names(finder.search(items, "invoce"))[0] == "invoice"                                     # one letter missing
    assert finder.search(items, "zebra") == [] and len(finder.search(items, "")) == len(items)


def saved():
    with open(config.PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def pick(name):
    return next(i for i in finder.scan(config.load())["items"] if i["name"] == name)


def test_your_own_skill_is_used_by_name(pc):
    finder.use(pick("systematic-debugging"), "coder")
    assert saved()["roles"]["coder"]["skills"] == ["systematic-debugging"] and not (pc / ".agentops/skills").exists()
    with pytest.raises(ValueError, match="already"):
        finder.use(pick("systematic-debugging"), "coder")


def test_a_plugins_skill_is_copied_so_an_update_cannot_change_it(pc):
    finder.use(pick("invoice"), "reviewer", repo="shop")
    assert saved()["repos"]["shop"]["settings"]["roles"]["reviewer"]["skills"] == ["invoice"]
    assert "Write invoices" in extras.prompt_text(config.load("shop")["extras"]["reviewer"], str(pc / "shop"))
    assert (pc / ".agentops/skills/invoice/SKILL.md").is_file()


def test_a_repository_role_starts_from_the_general_list(pc):
    finder.use(pick("systematic-debugging"), "coder")
    finder.use(pick("invoice"), "coder", repo="shop")
    assert config.load("shop")["extras"]["coder"]["skills"] == ["systematic-debugging", "invoice"]


def test_a_projects_skill_is_used_by_name_only_in_that_project(pc):
    finder.use(pick("shop-style"), "coder", repo="shop")
    assert not (pc / ".agentops/skills").exists()
    finder.use(pick("shop-style"), "final")
    assert (pc / ".agentops/skills/shop-style/SKILL.md").is_file()


def test_another_skill_with_the_same_name_is_not_replaced(pc):
    skill(pc / ".claude/skills", "invoice", "Something of mine")
    other = next(i for i in finder.scan(config.load())["items"] if i["name"] == "invoice" and i["source"] == "Plugins")
    with pytest.raises(ValueError, match="another skill"):
        finder.use(other, "coder")
    assert "roles" not in saved()


def test_a_skill_or_a_folder_can_be_offered_to_the_planner(pc):
    finder.use(pick("systematic-debugging"), "offer")
    finder.use(pick("shop-docs"), "offer")
    assert saved()["skills"] == {"offer": {"systematic-debugging": None}}
    assert saved()["knowledge_bases"] == {"shop-docs": (pc / "shop/docs").as_posix()}
    got = extras.offered(config.load(), str(pc / "shop"))
    assert list(got["skills"]) == ["systematic-debugging"] and list(got["knowledge_bases"]) == ["shop-docs"]


def test_a_document_folder_goes_to_a_role_by_name(pc):
    finder.use(pick("shop-docs"), "coder")
    assert saved()["roles"]["coder"]["knowledge_bases"] == ["shop-docs"]
    finder.use(pick("shop-docs"), "reviewer")                                    # the name is there already, for the same folder
    assert saved()["roles"]["reviewer"]["knowledge_bases"] == ["shop-docs"]


def test_a_skill_that_is_too_long_or_a_role_that_is_not_there_is_refused(pc):
    skill(pc / ".claude/skills", "huge", "Long", "x" * (extras.LIMIT + 1))
    with pytest.raises(ValueError, match="longer"):
        finder.use(pick("huge"), "coder")
    with pytest.raises(ValueError, match="role"):
        finder.use(pick("systematic-debugging"), "nobody")


def test_an_item_can_be_read_before_it_is_used(pc):
    assert "Find the cause" in finder.text(pick("systematic-debugging"))
    assert "- refunds.md: Refunds and payments" in finder.text(pick("shop-docs"))
