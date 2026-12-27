"""What the final review leaves open: which questions reach the user, and which are decided for them."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import decisions  # noqa: E402

SMALL = "VERDICT: FAIL\n- DECIDED: How long may a title be? -> 200 characters, because the planner does that too\nCut the title."


def test_a_small_decision_goes_through_and_is_listed():
    text = decisions.settle(SMALL, "important")
    assert text == SMALL and decisions.questions(text) == []
    assert decisions.decided(text) == [("How long may a title be?", "200 characters, because the planner does that too")]


@pytest.mark.parametrize("line", ["Should old rows be deleted? -> yes", "Which branch? -> merge it into main", "Which plan? -> the paid one, $5",
                                  "Where to? -> publish it on the site", "Open a pull request? -> yes", "Log it? -> also the password"])
def test_what_could_hurt_always_becomes_a_question(line):
    text = decisions.settle(f"VERDICT: FAIL\nDECIDED: {line}", "stuck")
    question, answer = line.split(" -> ")
    assert decisions.questions(text) == [question] and decisions.decided(text) == []
    assert f"OPTION: {answer}" in text.splitlines()


@pytest.mark.parametrize("line", ["Should hyphens in a row be merged? -> into one", "Which column first? -> the price, then the name",
                                  "Private helper or public? -> private, like the others", "Push the text down? -> no"])
def test_everyday_words_are_not_mistaken_for_danger(line):
    text = decisions.settle(f"VERDICT: FAIL\nDECIDED: {line}", "important")
    assert decisions.questions(text) == [] and len(decisions.decided(text)) == 1


def test_when_it_asks_everything_nothing_is_decided():
    text = decisions.settle(SMALL, "all")
    assert decisions.questions(text) == ["How long may a title be?"] and decisions.decided(text) == []


def test_only_when_stuck_takes_the_suggested_answer():
    asked = "VERDICT: FAIL\nQUESTION: Tabs or a sidebar?\nOPTION: Tabs\nOPTION: A sidebar"
    assert decisions.settle(asked, "important") == asked
    text = decisions.settle(asked, "stuck")
    assert decisions.questions(text) == [] and decisions.decided(text) == [("Tabs or a sidebar?", "Tabs")]
    risky = asked.replace("Tabs or a sidebar?", "Delete the old pages?")
    assert decisions.settle(risky, "stuck") == risky
    assert decisions.questions(decisions.settle("VERDICT: FAIL\nQUESTION: Which one?", "stuck")) == ["Which one?"]     # nothing to take


def test_a_line_without_an_answer_is_no_decision():
    assert decisions.decided("DECIDED: something") == [] and decisions.questions(decisions.settle("DECIDED: something", "stuck")) == ["something"]


def test_every_level_says_what_to_ask():
    assert "DECIDED:" not in decisions.RULES["all"] and "QUESTION:" in decisions.RULES["all"]
    for level in ("important", "stuck"):
        assert "DECIDED:" in decisions.RULES[level] and "deleting" in decisions.RULES[level]
