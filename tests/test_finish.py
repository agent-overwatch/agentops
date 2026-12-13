"""finish() runs the task's commands and checks, then commits, without a model."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import finish  # noqa: E402

def write(root, path, text):
    full = root / path
    full.parent.mkdir(parents=True, exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def read(root, path):
    with open(root / path, encoding="utf-8", newline="") as fh:
        return fh.read()


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "Test")
    write(tmp_path, "VERSION", "1.0.0\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def head_of(repo):
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def test_prepare_command_runs_and_its_changes_are_committed(repo):
    write(repo, "notes.txt", "x\n")
    ok, out = finish.finish(str(repo), "notes", [], ['python -c "open(\'VERSION\', \'w\').write(\'1.0.1\')"'])
    assert ok, out
    assert git(repo, "show", "HEAD:VERSION").stdout.strip() == "1.0.1"
    assert git(repo, "status", "--porcelain").stdout.strip() == ""


def test_failing_check_does_not_commit(repo):
    write(repo, "notes.txt", "x\n")
    head = head_of(repo)
    ok, out = finish.finish(str(repo), "notes", ['python -c "import sys; sys.exit(1)"'])
    assert ok is False and out
    assert head_of(repo) == head


def test_empty_after_checks_does_not_commit(repo):
    write(repo, "notes.txt", "x\n")
    head = head_of(repo)
    ok, out = finish.finish(str(repo), "notes", ['python -c "import os; os.remove(\'notes.txt\')"'])
    assert (ok, out) == (False, "nothing to commit")
    assert head_of(repo) == head
