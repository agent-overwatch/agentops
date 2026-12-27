"""clean_worktrees: which worktrees can go and why the others stay, and removing them with --delete."""
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import clean_worktrees  # noqa: E402


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def add_worktree(repo, tmp_path, name, status, note=True):
    """A factory/<name> worktree started from main, with a task file that says `status`. Also returns the task."""
    task = tmp_path / f"{name}.md"
    task.write_text(f"---\ntitle: {name}\nstatus: {status}\n---\nbody\n", encoding="utf-8")
    worktree = tmp_path / "worktrees" / f"factory-{name}"
    branch = f"factory/{name}"
    git(repo, "worktree", "add", "-q", str(worktree), "-b", branch, "main")
    if note:
        git(repo, "config", f"branch.{branch}.agentopsTask", str(task))
    return worktree, branch, task


def entry(repo, branch):
    return next(e for e in clean_worktrees.worktrees(str(repo)) if e[1] == branch)


@pytest.mark.parametrize("status", ["done", "cancelled"])
def test_merged_and_done_can_go(repo, tmp_path, status):
    worktree, branch, _ = add_worktree(repo, tmp_path, status, status)
    (worktree / ".agentops").mkdir()
    (worktree / ".agentops" / "REVIEW.md").write_text("x", encoding="utf-8")
    found, _, reason = entry(repo, branch)
    assert (os.path.normcase(found), reason) == (os.path.normcase(str(worktree)), "")
    assert clean_worktrees.worktrees(str(repo))[0][2]              # the main checkout stays


def test_not_a_factory_branch_stays(repo, tmp_path):
    worktree = tmp_path / "worktrees" / "feature"
    git(repo, "worktree", "add", "-q", str(worktree), "-b", "feature/x", "main")
    assert entry(repo, "feature/x")[2] == "not a factory branch"


def test_no_task_note_stays(repo, tmp_path):
    _, branch, _ = add_worktree(repo, tmp_path, "no-note", "done", note=False)
    assert entry(repo, branch)[2] == "no task note"


def test_missing_task_file_stays(repo, tmp_path):
    _, branch, _ = add_worktree(repo, tmp_path, "missing", "done", note=False)
    git(repo, "config", f"branch.{branch}.agentopsTask", str(tmp_path / "gone.md"))
    assert "missing" in entry(repo, branch)[2]


def test_unfinished_task_stays_even_on_a_branch_equal_to_the_base(repo, tmp_path):
    _, branch, _ = add_worktree(repo, tmp_path, "running", "running")
    assert entry(repo, branch)[2] == "task is running"


def test_uncommitted_changes_stay(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "dirty", "done")
    (worktree / "stray.txt").write_text("x\n", encoding="utf-8")
    assert entry(repo, branch)[2] == "uncommitted changes"


def test_unmerged_branch_stays(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "unmerged", "done")
    (worktree / "new.txt").write_text("new\n", encoding="utf-8")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-qm", "work")
    assert entry(repo, branch)[2] == "not merged into main"


def test_without_delete_nothing_changes(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "done", "done")
    assert clean_worktrees.main(["--repo", str(repo)]) == 0
    assert worktree.is_dir()
    assert git(repo, "branch", "--list", branch).stdout.strip()


def test_delete_removes_the_worktree_and_branch(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "done", "done")
    (worktree / ".agentops").mkdir()
    (worktree / ".agentops" / "REVIEW.md").write_text("x", encoding="utf-8")
    assert clean_worktrees.main(["--repo", str(repo), "--delete"]) == 0
    assert not worktree.exists()
    assert not git(repo, "branch", "--list", branch).stdout.strip()


def test_delete_refuses_a_modified_tracked_agentops_file(repo, tmp_path):
    (repo / "opencode.json").write_text('{"base": 1}\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "settings")
    worktree, branch, _ = add_worktree(repo, tmp_path, "tracked", "done")
    (worktree / "opencode.json").write_text('{"worker": 2}\n', encoding="utf-8")
    assert clean_worktrees.main(["--repo", str(repo), "--delete"]) == 1
    assert worktree.is_dir()
    assert (worktree / "opencode.json").read_text(encoding="utf-8") == '{"worker": 2}\n'
    assert git(repo, "branch", "--list", branch).stdout.strip()


def test_first_status_line_keeps_its_path(repo, tmp_path, capfd):
    (repo / "opencode.json").write_text('{"base": 1}\n', encoding="utf-8")
    (repo / "aopencode.json").write_text('{"base": 1}\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "settings")
    worktree, _, _ = add_worktree(repo, tmp_path, "first-line", "done")
    (worktree / "aopencode.json").write_text('{"changed": 1}\n', encoding="utf-8")
    assert not clean_worktrees._remove_files(str(worktree))
    assert (worktree / "opencode.json").read_text(encoding="utf-8") == '{"base": 1}\n'
    assert (worktree / "aopencode.json").read_text(encoding="utf-8") == '{"changed": 1}\n'
    assert "aopencode.json" in capfd.readouterr().err


def test_delete_leaves_a_worktree_that_must_stay(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "running", "running")
    assert clean_worktrees.main(["--repo", str(repo), "--delete"]) == 0
    assert worktree.is_dir()
    assert git(repo, "branch", "--list", branch).stdout.strip()


def test_refuses_a_change_that_is_not_agentops(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "stray", "done")
    entries = clean_worktrees.worktrees(str(repo))
    (worktree / "stray.txt").write_text("mine\n", encoding="utf-8")
    assert clean_worktrees.remove(str(repo), entries) == 1
    assert (worktree / "stray.txt").is_file()
    assert worktree.is_dir()
    assert git(repo, "branch", "--list", branch).stdout.strip()


def test_one_refusal_does_not_stop_the_rest(repo, tmp_path):
    keep, keep_branch, _ = add_worktree(repo, tmp_path, "keep", "done")
    gone, gone_branch, _ = add_worktree(repo, tmp_path, "gone", "done")
    entries = clean_worktrees.worktrees(str(repo))
    (keep / "mine.txt").write_text("mine\n", encoding="utf-8")
    assert clean_worktrees.remove(str(repo), entries) == 1
    assert keep.is_dir()
    assert git(repo, "branch", "--list", keep_branch).stdout.strip()
    assert not gone.exists()
    assert not git(repo, "branch", "--list", gone_branch).stdout.strip()


def test_unreadable_task_file_stays(repo, tmp_path):
    _, branch, _ = add_worktree(repo, tmp_path, "broken", "done", note=False)
    broken = tmp_path / "broken.md"
    broken.write_bytes(b"---\ntitle: \xff\n---\nbody\n")
    git(repo, "config", f"branch.{branch}.agentopsTask", str(broken))
    assert "cannot be read" in entry(repo, branch)[2]


def test_missing_folder_stays(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "gone-folder", "done")
    shutil.rmtree(worktree)
    assert entry(repo, branch)[2] == "folder is missing"


def test_main_checkout_is_never_removed(repo, tmp_path):
    add_worktree(repo, tmp_path, "done", "done")
    assert clean_worktrees.worktrees(str(repo))[0][2] == "main checkout"
    assert clean_worktrees.main(["--repo", str(repo), "--delete"]) == 0
    assert repo.is_dir()


def test_repo_at_a_linked_worktree_keeps_the_main_checkout(repo, tmp_path):
    worktree, _, _ = add_worktree(repo, tmp_path, "linked", "running")
    entries = clean_worktrees.worktrees(str(worktree))
    assert entries[0][2] == "main checkout"
    assert os.path.normcase(os.path.abspath(entries[0][0])) == os.path.normcase(str(repo))
    assert clean_worktrees.main(["--repo", str(worktree), "--delete"]) == 0
    assert repo.is_dir()


def test_bad_base_exits_1_and_changes_nothing(repo, tmp_path):
    worktree, branch, _ = add_worktree(repo, tmp_path, "done", "done")
    assert clean_worktrees.main(["--repo", str(repo), "--base", "nope", "--delete"]) == 1
    assert worktree.is_dir()
    assert git(repo, "branch", "--list", branch).stdout.strip()
