"""Text changes must give the same data as the same change on plain data, and leave the other lines alone."""
import copy
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import yamledit  # noqa: E402

TEXT = """# top
a:
  list:        # which
    - one      # first
    - two

  # tiers: later
  flow: [x, y]   # flow
  text: 'q: 1'
b: {c: {d: 1}, e: 'z, z'}

# about f
f:
g:
- same
- column
# about h
h:
  long: |
    line
    line
  only: 3 # three
i: plain # end
# last words
"""
PUTS = [(["a", "list"], ["two", "three"]), (["a", "list"], []), (["a", "list"], ["one"]), (["a", "flow"], ["y", "a, b", "on"]),
        (["a", "text"], "no"), (["a", "new"], True), (["b", "c", "d"], 2), (["b", "c", "x", "y"], None), (["b", "n"], ["k"]),
        (["f"], 1), (["f", "deep", "er"], ["v"]), (["g"], ["same", "new"]), (["h", "only"], None), (["h", "z"], 1.5),
        (["i"], {"path": "C:/x", "more": {"y": [1]}}), (["new", "one"], {"k": "v"}), (["a", "list"], {"now": "a mapping"}), (["g"], 7)]
DROPS = [["a", "list"], ["a", "text"], ["b", "c", "d"], ["b", "e"], ["b"], ["f"], ["g"], ["h", "long"], ["h", "only"], ["i"], ["a"]]


def comments(text):
    return [line for line in text.split("\n") if line.strip().startswith("#")]


@pytest.mark.parametrize("path, value", PUTS)
def test_put(path, value):
    want = yaml.safe_load(TEXT)
    yamledit.assign(want, path, copy.deepcopy(value))
    got = yamledit.put(TEXT, path, value)
    assert yaml.safe_load(got) == want and comments(got) == comments(TEXT)


@pytest.mark.parametrize("path", DROPS)
def test_drop(path):
    want = yaml.safe_load(TEXT)
    yamledit.remove(want, path)
    got = yamledit.drop(TEXT, path)
    assert yaml.safe_load(got) == want
    assert [c for c in comments(TEXT) if c not in comments(got)] in ([], ["  # tiers: later"])      # inside what was dropped


def test_what_stays_keeps_its_line():
    assert "    - one      # first\n    - three\n\n  # tiers: later" in yamledit.put(TEXT, ["a", "list"], ["one", "three"])
    assert "text: 'no'" in yamledit.put(TEXT, ["a", "text"], "no") and "only: 4 # three" in yamledit.put(TEXT, ["h", "only"], 4)


def test_an_empty_or_comment_only_file():
    for text in ("", "# only this\n", "# no newline"):
        got = yamledit.put(text, ["a", "b"], [1])
        assert yaml.safe_load(got) == {"a": {"b": [1]}} and got.startswith(text)
    assert yamledit.put("{a: 1}", ["b"], 2).strip() == "{a: 1, b: 2}"
    with pytest.raises(ValueError):
        yamledit.drop(TEXT, ["a", "nope"])


def test_a_last_key_goes_with_the_ones_above_it():
    assert yamledit.drop("x: 1\na:\n  b:\n    c: 1\n# end\n", ["a", "b", "c"]) == "x: 1\n# end\n"
