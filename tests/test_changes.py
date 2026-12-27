"""Finished changes on the dashboard: what is listed, what a change holds, and merging it on the user's click."""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import changes  # noqa: E402
import open_pr  # noqa: E402

TASK = {"title": "Shorter names", "body": "Cut them", "work_item": ""}


def git(folder, *args):
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8", check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def shop(tmp_path, monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "T"), monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    monkeypatch.setattr(changes, "_SEEN", {})
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "names.py").write_text("LIMIT = 80\n")
    (repo / "other.py").write_text("x = 1\n")
    git(repo, "add", "-A"), git(repo, "commit", "-qm", "Start")
    return repo


def ready(repo, name="names", text="LIMIT = 40\n", file="names.py", start="main", **task):
    tree = repo.parent / f"tree-{name}"
    git(repo, "worktree", "add", "-q", str(tree), "-b", f"factory/{name}", start)
    (tree / file).write_text(text)
    git(tree, "add", "-A"), git(tree, "commit", "-qm", name)
    open_pr.mark_ready(str(tree), dict(TASK, **task), "VERDICT: PASS\nFine.")
    return tree


def listed(repo):
    return changes.listing({"shop": {"path": str(repo)}})


def only(repo):
    (item,) = listed(repo)
    return item


def test_a_ready_change_is_listed_until_it_is_merged(shop):
    ready(shop)
    item = only(shop)
    assert (item["title"], item["repo"], item["branch"], item["into"], item["stale"]) == ("Shorter names", "shop", "factory/names", "main", "")
    assert changes.merge(item) == "merged into main; nothing was pushed"
    assert (shop / "names.py").read_text() == "LIMIT = 40\n" and listed(shop) == []


def test_what_was_merged_by_hand_is_not_listed(shop):
    tree = ready(shop)
    assert changes.open_here(str(tree)) is True
    git(shop, "merge", "-q", "factory/names")
    changes._SEEN.clear()
    assert listed(shop) == [] and changes.open_here(str(tree)) is False


def test_a_change_that_a_later_one_holds_is_listed_once(shop):
    ready(shop)
    ready(shop, "after", "y = 2\n", "new.py", start="factory/names", title="After")
    assert [i["title"] for i in listed(shop)] == ["After"]


def test_the_files_and_lines_of_a_change(shop):
    ready(shop)
    (shop / "other.py").write_text("x = 5\n")
    git(shop, "commit", "-qam", "Meanwhile")                       # not part of the change
    got = changes.view(only(shop))
    assert [(f["path"], f["added"], f["deleted"]) for f in got["files"]] == [("names.py", 1, 1)]
    assert "-LIMIT = 80" in got["files"][0]["patch"] and "+LIMIT = 40" in got["files"][0]["patch"]
    assert got["clashes"] == [] and got["verdict"].endswith("Fine.") and got["cut"] is False


def test_names_with_spaces_and_letters_and_files_that_are_not_text(shop):
    tree = ready(shop, file="zwölf äpfel.md", text="a\n")
    (tree / "logo.bin").write_bytes(b"\0\1\2")
    git(tree, "mv", "other.py", "moved.py")
    git(tree, "add", "-A"), git(tree, "commit", "-qm", "more")
    open_pr.mark_ready(str(tree), TASK, "ok")
    files = {f["path"]: f for f in changes.view(only(shop))["files"]}
    assert set(files) == {"zwölf äpfel.md", "logo.bin", "moved.py", "other.py"} and files["zwölf äpfel.md"]["patch"].endswith("+a")
    assert files["logo.bin"]["added"] is None


def test_a_very_large_change_is_cut(shop, monkeypatch):
    monkeypatch.setattr(changes, "MOST", 200)
    ready(shop, text="".join(f"line {n}\n" for n in range(500)))
    got = changes.view(only(shop))
    assert got["cut"] is True and len(got["files"][0]["patch"]) <= 200 and got["files"][0]["added"] == 500


def test_a_clash_is_said_before_and_nothing_is_merged(shop):
    ready(shop)
    (shop / "names.py").write_text("LIMIT = 60\n")
    git(shop, "commit", "-qam", "Mine")
    item, head = only(shop), git(shop, "rev-parse", "HEAD")
    assert changes.view(item)["clashes"] == ["names.py"]
    with pytest.raises(ValueError, match="names.py"):
        changes.merge(item)
    assert git(shop, "rev-parse", "HEAD") == head and git(shop, "status", "--porcelain") == ""


def test_your_own_unsaved_work_is_never_lost(shop):
    ready(shop)
    (shop / "names.py").write_text("LIMIT = 70\n")
    with pytest.raises(ValueError, match="names.py"):
        changes.merge(only(shop))
    assert (shop / "names.py").read_text() == "LIMIT = 70\n"
    git(shop, "checkout", "names.py")
    (shop / "other.py").write_text("x = 9\n")                      # a file the change does not touch is no reason to stop
    changes.merge(only(shop))
    assert (shop / "other.py").read_text() == "x = 9\n"


def test_it_only_merges_what_was_checked_and_where_you_were_told(shop):
    tree = ready(shop)
    item = only(shop)
    git(shop, "switch", "-qc", "elsewhere")
    with pytest.raises(ValueError, match="now on elsewhere"):
        changes.merge(item)
    git(shop, "switch", "-q", "main")
    (tree / "names.py").write_text("LIMIT = 1\n")
    changes._SEEN.clear()
    assert "changed after" in only(shop)["stale"]
    with pytest.raises(ValueError, match="changed after"):
        changes.merge(item)
    git(tree, "commit", "-qam", "later")
    with pytest.raises(ValueError, match="changed after"):
        changes.merge(item)
    assert (shop / "names.py").read_text() == "LIMIT = 80\n"


def test_no_merge_while_another_one_is_unfinished_or_no_branch_is_checked_out(shop):
    ready(shop)
    item = only(shop)
    (shop / ".git" / "MERGE_HEAD").write_text(git(shop, "rev-parse", "factory/names"))
    with pytest.raises(ValueError, match="unfinished"):
        changes.merge(item)
    (shop / ".git" / "MERGE_HEAD").unlink()
    git(shop, "checkout", "-q", "--detach")
    changes._SEEN.clear()
    assert only(shop)["into"] == ""
    with pytest.raises(ValueError, match="no branch"):
        changes.merge(only(shop))


def test_a_folder_that_is_gone_or_no_project_does_not_break_the_list(shop, tmp_path):
    ready(shop)
    assert [i["repo"] for i in changes.listing({"gone": {"path": str(tmp_path / "gone")}, "shop": {"path": str(shop)}})] == ["shop"]


def test_the_marker_still_says_what_was_checked(shop):
    tree = ready(shop)
    changes.merge(only(shop))
    with open(open_pr._marker(str(tree)), encoding="utf-8") as f:
        assert json.load(f)["merged"] and not open_pr.waiting(str(tree))
