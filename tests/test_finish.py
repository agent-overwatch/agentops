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


def task(**more):
    return {"title": "t", "allowed": ["notes.txt", "VERSION"], "forbidden": [], "checks": [], **more}


def makes(path, text="x"):
    return f'python -c "open(\'{path}\', \'w\').write(\'{text}\')"'


def test_a_finish_command_cannot_add_a_file_the_task_does_not_allow(repo):
    write(repo, "notes.txt", "x\n")
    head = head_of(repo)
    with pytest.raises(finish.Refused, match="outside allowed paths: build.txt"):
        finish.finish(str(repo), "notes", [], [makes("build.txt")], task=task())
    assert head_of(repo) == head


def test_what_the_checks_leave_behind_is_looked_at_too(repo):
    write(repo, "notes.txt", "x\n")
    head = head_of(repo)
    ok, out = finish.finish(str(repo), "notes", [makes("left.txt")], task=task())
    assert ok is False and "outside allowed paths: left.txt" in out
    key = "sk-" + "a" * 30
    os.remove(repo / "left.txt")
    ok, out = finish.finish(str(repo), "notes", [makes("notes.txt", key)], task=task())
    assert ok is False and "secret" in out and head_of(repo) == head


def test_allowed_finish_changes_are_committed(repo):
    write(repo, "notes.txt", "x\n")
    ok, out = finish.finish(str(repo), "notes", [], [makes("VERSION", "1.0.1")], task=task())
    assert ok and git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split() == ["VERSION", "notes.txt"]


def test_what_the_worker_staged_on_the_side_is_not_committed(repo):
    write(repo, "notes.txt", "x\n")
    write(repo, ".agentops/prompt.md", "x\n")
    git(repo, "add", "-f", ".agentops/prompt.md")
    ok, out = finish.finish(str(repo), "notes", [], task=task())
    assert ok and git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split() == ["notes.txt"]


def test_a_failing_check_does_not_repeat_a_secret(repo):
    write(repo, "notes.txt", "x\n")
    key = "sk-" + "a1" * 15
    ok, out = finish.finish(str(repo), "notes", [f"python -c \"import sys; print('{key[:9]}' + '{key[9:]}'); sys.exit(1)\""])
    assert ok is False and key not in out and "looks like an API key" in out
