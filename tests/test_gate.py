"""The gate must protect Claude config from any task and keep secrets out of the checks it runs."""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gate  # noqa: E402


@pytest.fixture
def worktree(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    (tmp_path / "base.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "init"], check=True)
    return tmp_path


def write(root, path):
    full = root / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text("x\n", encoding="utf-8")


def task(**more):
    return {"title": "t", "allowed": [], "forbidden": [], "checks": [], **more}


def test_claude_config_is_always_forbidden(worktree):
    for path in (".claude/settings.json", "CLAUDE.md", "sub/CLAUDE.md"):
        write(worktree, path)
    report = gate.run(str(worktree), task(allowed=["*", ".claude/*", "CLAUDE.md"]))
    assert report["ok"] is False
    for path in (".claude/settings.json", "CLAUDE.md", "sub/CLAUDE.md"):
        assert f"forbidden: {path}" in report["scope"]


def test_checks_do_not_see_secrets(worktree, monkeypatch):
    monkeypatch.setenv("FLY_API_TOKEN", "secret")
    monkeypatch.setenv("GH_TOKEN", "secret")
    write(worktree, "changed.py")
    cmd = ("python -c \"import os,sys; sys.exit(1 if os.environ.get('FLY_API_TOKEN') "
           "or os.environ.get('GH_TOKEN') else 0)\"")
    report = gate.run(str(worktree), task(allowed=["*"], checks=[cmd]))
    assert report["checks"][0]["ok"] is True
    assert report["ok"] is True


def test_overlap_of_file_lists():
    assert gate.overlap(["src/*"], ["src/app.py"]) and gate.overlap(["src/*"], ["src/web/*"])
    assert gate.overlap(["a.py", "b.py"], ["b.py"]) and gate.overlap(["*.md"], ["docs/*"])
    assert not gate.overlap(["src/a.py"], ["src/b.py"]) and not gate.overlap(["src/*"], ["docs/*"])
    assert not gate.overlap(["src/*.py"], ["src/*.css"]) and not gate.overlap([], ["src/*"])


def test_checks_do_not_run_on_a_change_that_is_out_of_bounds(worktree):
    write(worktree, "other.py")
    command = "python -c \"open('ran.txt', 'w').close()\""
    report = gate.run(str(worktree), task(allowed=["app.py"], checks=[command]))
    assert report["scope"] == ["outside allowed paths: other.py"] and report["ok"] is False
    assert report["checks"] == [] and not (worktree / "ran.txt").exists()


def test_a_renamed_file_counts_under_both_names(worktree):
    subprocess.run(["git", "-C", str(worktree), "mv", "base.txt", "new.txt"], check=True)
    report = gate.run(str(worktree), task(allowed=["new.txt"]))
    assert report["files"] == ["base.txt", "new.txt"] and report["scope"] == ["outside allowed paths: base.txt"]


KEY = "sk-" + "a1" * 15                     # built here, so that this file does not look like it holds one
PEM = "-----BEGIN RSA PRIVATE" + " KEY-----"


def test_a_found_secret_is_named_by_its_place_and_never_repeated(worktree):
    (worktree / "app.py").write_text(f"one\ntwo\nkey = '{KEY}'\n", encoding="utf-8")
    (worktree / "base.txt").write_text(f"base\n++ {KEY}\n", encoding="utf-8")       # git prints this one as +++
    report = gate.run(str(worktree), task(allowed=["*"]))
    assert sorted(report["secrets"]) == ["app.py line 3 looks like an API key", "base.txt line 2 looks like an API key"]
    assert report["ok"] is False and KEY not in str(report)


def test_what_a_check_prints_is_cleaned(worktree):
    write(worktree, "changed.py")
    command = f"python -c \"import sys; print('using ' + '{KEY[:9]}' + '{KEY[9:]}'); sys.exit(1)\""
    [check] = gate.run(str(worktree), task(allowed=["*"], checks=[command]))["checks"]
    assert check["tail"] == ["using [removed: looks like an API key]"]


@pytest.mark.parametrize("text, clean", [
    (f"a {KEY}, b", "a [removed: looks like an API key], b"),
    ('password = "correct horse battery"', 'password = "[removed: looks like a password]"'),
    ("ghp_" + "a" * 36, "[removed: looks like a GitHub token]"),
    ("Authorization: Bearer " + "x1" * 20, "Authorization: Bearer [removed: looks like a sign-in token]"),
    (f"{PEM}\nMIIEow==\nab+/\n-----END RSA PRIVATE" + " KEY-----\nafter", "[removed: looks like a private key]\nafter"),
    ("task: C:/logs/task-check-the-setup-menu-again.md", "task: C:/logs/task-check-the-setup-menu-again.md"),
    ("tokens: 126473, token = get_token()", "tokens: 126473, token = get_token()")])
def test_redact(text, clean):
    assert gate.redact(text) == clean and gate.redact(clean) == clean


def test_a_line_of_a_log_stays_readable_json():
    event = {"type": "tool_use", "part": {"input": {"password": "correct-horse-battery", "command": f'KEY="{KEY}" run'},
                                          "output": [f'{PEM}\nMII\n', 'token = "abcdefghijklmnop"', 3]}}
    line = json.dumps(event) + "\n"
    clean = gate.redact_line(line)
    part = json.loads(clean)["part"]
    assert clean.endswith("\n") and part["input"] == {"password": "[removed: looks like a password]",
                                                      "command": 'KEY="[removed: looks like an API key]" run'}
    assert part["output"] == ["[removed: looks like a private key]", 'token = "[removed: looks like a password]"', 3]
    assert gate.redact_line('{"type": "x",  "a": 1}\n') == '{"type": "x",  "a": 1}\n'      # nothing found: not rewritten
    assert gate.redact_line(f"not json {KEY}\n") == "not json [removed: looks like an API key]\n"
