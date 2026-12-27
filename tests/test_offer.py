"""Which skills and knowledge bases the planner may choose from, and knowledge bases that are a plain folder."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import extras  # noqa: E402
import plan  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(extras, "HOME", str(tmp_path))
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.delenv(config.PROJECT, raising=False)
    write(tmp_path / ".claude/skills/debugging/SKILL.md", "---\nname: debugging\ndescription: Use when: a test fails\n---\nLook.\n")
    write(tmp_path / ".agentops/skills/copied/SKILL.md", "---\nname: copied\ndescription: |\n  A kept\n  copy\n---\nBody.\n")
    write(tmp_path / "docs/pay/refunds.md", "# How refunds work\n\nText\n")
    write(tmp_path / "docs/pay/deep/errors.md", "no heading\n")
    write(tmp_path / "docs/pay/logo.png", "x")
    return tmp_path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def settings(home, text):
    write(home / ".agentops/config.yaml", text)
    return config.load()


def test_nothing_is_offered_without_settings(home):
    cfg = config.load()
    assert extras.offered(cfg, str(home)) == {"skills": {}, "knowledge_bases": {}}
    assert plan.menu(extras.offered(cfg, str(home))) == ""


def test_the_list_says_when_to_use_each(home):
    cfg = settings(home, f"skills:\n  offer:\n    debugging:\n    copied: only for copies\n    gone:\n"
                         f"knowledge_bases:\n  payments: {(home / 'docs/pay').as_posix()}\n")
    got = extras.offered(cfg, str(home))
    assert got == {"skills": {"debugging": "Use when: a test fails", "copied": "only for copies"},
                   "knowledge_bases": {"payments": "2 documents, such as How refunds work"}}
    text = plan.menu(got)
    assert "- debugging: Use when: a test fails" in text and "- payments: 2 documents" in text


def test_a_description_over_several_lines_is_read(home):
    assert extras.describe(str(home / ".agentops/skills/copied/SKILL.md")) == "A kept copy"


def test_a_wrong_offer_is_refused(home):
    for wrong in ("skills: [a]", "skills: {offer: 3}", "skills: {offer: {'../x': }}", "skills: {offer: {a: [1]}}", "skills: {folders: here}"):
        with pytest.raises(ValueError):
            settings(home, wrong + "\n")
    assert settings(home, "skills: {ofer: {}}\n")["warnings"] == ["unknown setting skills.ofer: did you mean offer?"]


def one_task(**more):
    return {"tasks": [dict({"name": "a", "title": "A", "instructions": "Do", "allowed": ["a.py"], "checks": ["pytest"]}, **more)]}


def test_a_planned_task_can_only_name_what_was_offered(home, tmp_path):
    offered = {"skills": {"debugging": "x", "b": "x", "c": "x"}, "knowledge_bases": {"payments": "y"}}
    check = lambda **more: plan.problems(one_task(**more), {}, ["cheap"], offered)
    assert check() == [] and check(skills=["debugging"], knowledge_bases=["payments"]) == []
    assert "skills names wow" in check(skills=["wow"])[0] and "knowledge_bases names x" in check(knowledge_bases=["x"])[0]
    assert "at most 2" in check(skills=["debugging", "b", "c"])[0] and check(skills="debugging")
    assert plan.problems(one_task(skills=["debugging"]), {}, ["cheap"])                # nothing offered
    good = one_task(skills=["debugging"], knowledge_bases=["payments"], pull_request=True)
    assert plan.problems(good, {}, ["cheap"], offered) == []
    folder = plan.write(str(tmp_path / "tasks"), "p", good, "goal", "planned")
    task = plan.load_task(os.path.join(folder, "p-a.md"))
    assert (task["skills"], task["knowledge_bases"]) == (["debugging"], ["payments"])
    with open(os.path.join(folder, "PLAN.md"), encoding="utf-8") as f:
        assert "debugging" in f.read()


def test_a_folder_without_an_index_gets_one_for_the_run(home, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    [text] = extras.knowledge_bases([str(home / "docs/pay")], str(work))
    assert text.startswith("# Knowledge base: pay") and "- refunds.md: How refunds work" in text and "- deep/errors.md" in text
    assert (work / ".agentops/kb/1-pay/refunds.md").is_file() and not (work / ".agentops/kb/1-pay/logo.png").exists()
    assert sorted(os.listdir(home / "docs/pay")) == ["deep", "logo.png", "refunds.md"]          # the folder itself is as it was
    with pytest.raises(ValueError):
        extras.knowledge_bases([str(home / "nowhere")], str(work))


def test_copied_skills_are_found_after_your_own(home, tmp_path):
    assert extras.find_skill("copied", str(tmp_path)).replace("\\", "/").endswith(".agentops/skills/copied/SKILL.md")
    write(home / ".claude/skills/copied/SKILL.md", "mine")
    assert ".claude" in extras.find_skill("copied", str(tmp_path))
