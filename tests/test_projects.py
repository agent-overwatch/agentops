"""Adding a project from the dashboard: what a folder is, git set up in it, and the folder dialog."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import projects  # noqa: E402


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=False).stdout.strip()


@pytest.fixture(autouse=True)
def someone(tmp_path, monkeypatch):
    """A git identity of its own, and no settings of the person running the tests."""
    (tmp_path / "gitconfig").write_text("[user]\n\tname = T\n\temail = t@example.com\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "My shop").mkdir()
    return tmp_path / "My shop"


def test_a_plain_folder_needs_git_and_looking_changes_nothing(folder):
    (folder / "app.py").write_text("print(1)\n")
    got = projects.look(str(folder))
    assert (got["state"], got["name"], got["files"], got["left_out"]) == ("new", "My-shop", 1, [])
    assert os.listdir(folder) == ["app.py"]


def test_setting_up_saves_the_files_as_a_first_commit(folder):
    (folder / "app.py").write_text("print(1)\n")
    projects.setup(str(folder))
    assert git(folder, "ls-files") == "app.py" and git(folder, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert projects.look(str(folder))["state"] == "ready"


def test_an_empty_folder_gets_an_empty_first_commit(folder):
    projects.setup(str(folder))
    assert git(folder, "rev-list", "--count", "HEAD") == "1"


def test_git_without_a_commit_gets_its_first_one(folder):
    git(folder, "init", "-b", "trunk")
    (folder / "a.txt").write_text("a")
    assert projects.look(str(folder))["state"] == "empty"
    projects.setup(str(folder))
    assert git(folder, "ls-files") == "a.txt" and git(folder, "branch", "--show-current") == "trunk"


def test_secrets_and_installed_packages_stay_out_of_the_first_commit(folder):
    (folder / "app.py").write_text("x = 1\n")
    (folder / ".env").write_text("KEY=1\n")
    (folder / "deploy.pem").write_text("x")
    (folder / "settings.py").write_text('api_key = "abcdefghijklmnop1234"\n')
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "x.js").write_text("x")
    assert projects.look(str(folder))["left_out"] == [".env", "deploy.pem", "settings.py"]
    projects.setup(str(folder))
    assert git(folder, "ls-files") == "app.py"
    assert (folder / ".env").exists() and not (folder / ".gitignore").exists()
    assert git(folder, "status", "--porcelain") == ""


def test_a_folder_inside_a_project_gives_that_project(folder):
    projects.setup(str(folder))
    (folder / "src").mkdir()
    got = projects.look(str(folder / "src"))
    assert os.path.samefile(got["path"], folder) and got["inside"] is True


def test_a_project_that_is_there_is_never_committed_to(folder):
    projects.setup(str(folder))
    (folder / "new.txt").write_text("x")
    with pytest.raises(ValueError, match="already"):
        projects.setup(str(folder))
    assert git(folder, "rev-list", "--count", "HEAD") == "1"


def test_folders_that_must_not_become_a_project(folder, monkeypatch):
    for path in ("", "shop", str(folder / "nope")):
        with pytest.raises(ValueError, match="no such folder"):
            projects.look(path)
    monkeypatch.setattr(projects, "HOME", str(folder / "in" / "here"))
    (folder / "in" / "here").mkdir(parents=True)
    for path in (folder / "in" / "here", folder / "in"):                 # the home folder, and what holds it
        with pytest.raises(ValueError, match="too much"):
            projects.look(str(path))


def test_a_folder_that_holds_another_project_or_too_many_files_is_refused(folder, monkeypatch):
    (folder / "one").mkdir()
    projects.setup(str(folder / "one"))
    with pytest.raises(ValueError, match="another git project: one"):
        projects.look(str(folder))
    (folder / "two").mkdir()
    for n in range(4):
        (folder / "two" / f"{n}.txt").write_text("x")
    monkeypatch.setattr(projects, "MOST_FILES", 3)
    with pytest.raises(ValueError, match="more than 3 files"):
        projects.look(str(folder / "two"))


def test_without_a_name_in_git_nothing_is_created(folder, tmp_path):
    (tmp_path / "gitconfig").write_text("")
    with pytest.raises(ValueError, match="user.email"):
        projects.setup(str(folder))
    assert os.listdir(folder) == []


def test_the_dialog_runs_in_a_program_of_its_own(monkeypatch, folder):
    ran = []

    def run(cmd, **kw):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, str(folder).replace(os.sep, "/") + "\n", "")
    monkeypatch.setattr(projects.subprocess, "run", run)
    assert projects.pick(str(folder)) == str(folder)
    assert ran[0][1:] == [projects.__file__, "--pick", str(folder)] and "pythonw" not in ran[0][0]
    projects.pick("not a folder")
    assert ran[1][-1] == ""


def test_only_one_dialog_at_a_time_and_a_broken_one_says_what_to_do(monkeypatch):
    with projects._PICKING:
        with pytest.raises(ValueError, match="already open"):
            projects.pick()
    monkeypatch.setattr(projects.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "no tkinter"))
    with pytest.raises(ValueError, match="type the folder"):
        projects.pick()
