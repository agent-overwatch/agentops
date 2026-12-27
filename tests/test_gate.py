"""The gate must protect Claude config from any task and keep secrets out of the checks it runs."""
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
