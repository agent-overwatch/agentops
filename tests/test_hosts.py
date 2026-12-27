import io
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import hosts  # noqa: E402
import loop  # noqa: E402
import open_pr  # noqa: E402
from adapters import common  # noqa: E402

WEB = "https://dev.azure.com/acme/My%20Shop/_git/api"


@pytest.mark.parametrize("remote", [
    "https://dev.azure.com/acme/My%20Shop/_git/api",
    "https://someone@dev.azure.com/acme/My%20Shop/_git/api",
    "git@ssh.dev.azure.com:v3/acme/My%20Shop/api",
    "https://acme.visualstudio.com/DefaultCollection/My%20Shop/_git/api",
])
def test_azure_remotes(remote):
    repo = hosts.parse(remote)
    assert (repo.host, repo.org, repo.project, repo.repo, repo.web) == (
        "azure", "https://dev.azure.com/acme", "My Shop", "api", WEB)


def test_github_and_unknown_remotes():
    assert hosts.parse("git@github.com:me/shop.git").name == "me/shop"
    assert hosts.parse("https://example.com/me/shop") is None


def test_links_for_work_items_and_pull_requests(monkeypatch):
    monkeypatch.setattr(common, "repo_of", lambda cwd: hosts.parse(WEB))
    monkeypatch.setattr(hosts, "repo_of", lambda cwd: hosts.parse(WEB))
    [(number, _)] = common.ISSUE_COMMAND.findall("az boards work-item show --id 41")
    assert common.issue_link({"issue": (None, number), "cwd": "x"}) == {
        "url": "https://dev.azure.com/acme/My%20Shop/_workitems/edit/41", "label": "api#41"}
    assert common.find_issue("please do AB#7") == (None, "7")
    assert hosts.pr_links("az repos pr create --title x", '{"pullRequestId": 12}', "x") == {WEB + "/pullrequest/12": "api!12"}
    assert hosts.pr_links("git status", '{"pullRequestId": 12}', "x") == {}


def test_az_state_and_argument_cleaning(monkeypatch):
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        answer = ([{"status": "rejected"}, {"status": "running"}] if "policy" in cmd
                  else {"status": "active", "reviewers": [{"vote": 10}, {"vote": -5}]})
        return subprocess.CompletedProcess(cmd, 0, json.dumps(answer), "")

    monkeypatch.setattr(hosts.shutil, "which", lambda name: "az.cmd")
    monkeypatch.setattr(hosts.subprocess, "run", run)
    assert hosts.azure_state(WEB + "/pullrequest/12") == "active, 1 approved, 1 waiting or rejected, 1 check failed, 1 running"
    hosts.az("repos", "pr", "create", "--title", 'x" & calc %PATH%\nnext')
    assert not set('&%"\n') & set(seen[-1][5])


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A branch with one commit, a bare remote, and a host that stands in for the service."""
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(tmp_path / "remote.git")], check=True)
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(tmp_path / "work")], check=True,
                   capture_output=True)
    work = tmp_path / "work"
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "Test")
    for branch in ("main", "factory/x"):
        if branch != "main":
            git(work, "checkout", "-qb", branch)
        (work / "a.txt").write_text(branch, encoding="utf-8")
        git(work, "add", "-A")
        git(work, "commit", "-qm", branch)
        if branch == "main":
            git(work, "push", "-q", "origin", "main")
    monkeypatch.setattr(open_pr, "READY", str(tmp_path / "ready"))
    monkeypatch.setattr(hosts, "repo_of", lambda cwd: hosts.parse(WEB))
    calls = []

    def az(*args, **kwargs):
        calls.append(args)
        return [] if args[2] == "list" else {"pullRequestId": 5}

    monkeypatch.setattr(hosts, "az", az)
    return work, calls


TASK = {"title": "Fix AB#9", "body": "Do it.", "work_item": ""}


def test_ready_branch_is_pushed_and_gets_a_pull_request(work):
    path, calls = work
    open_pr.mark_ready(str(path), TASK, "VERDICT: PASS")
    assert open_pr.open_pr(str(path)) == WEB + "/pullrequest/5"
    assert git(path, "ls-remote", "origin", "factory/x").split()[0] == git(path, "rev-parse", "HEAD")
    create = calls[-1]
    assert create[2] == "create" and create[create.index("--target-branch") + 1] == "main"
    assert create[create.index("--work-items") + 1] == "9"


def test_unchecked_or_changed_work_is_not_pushed(work):
    path, calls = work
    with pytest.raises(RuntimeError, match="not marked ready"):
        open_pr.open_pr(str(path))
    open_pr.mark_ready(str(path), TASK, "VERDICT: PASS")
    (path / "late.txt").write_text("x", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed after"):
        open_pr.open_pr(str(path))
    assert not calls and not git(path, "ls-remote", "origin", "factory/x")


def test_default_branch_is_never_pushed(work):
    path, _ = work
    git(path, "checkout", "-q", "main")
    open_pr.mark_ready(str(path), TASK, "VERDICT: PASS")
    with pytest.raises(RuntimeError, match="will not push main"):
        open_pr.open_pr(str(path))


@pytest.mark.parametrize("mode, said", [("ask", "python open_pr.py"), ("auto", "pull request: https://pr/1")])
def test_loop_opens_only_when_set_to_auto(monkeypatch, mode, said):
    monkeypatch.setattr(open_pr, "mark_ready", lambda *a: None)
    monkeypatch.setattr(open_pr, "open_pr", lambda worktree: "https://pr/1")
    monkeypatch.setattr(config, "load", lambda: {"pull_requests": mode})
    assert said in loop.publish("w", TASK, "VERDICT: PASS")


def test_short_azure_remote_uses_the_repository_as_project():
    repo = hosts.parse("https://dev.azure.com/acme/_git/api")
    assert (repo.project, repo.web) == ("api", "https://dev.azure.com/acme/api/_git/api")


def test_task_text_cannot_add_options_or_load_files(work):
    path, calls = work
    open_pr.mark_ready(str(path), dict(TASK, body="--auto-complete true\n@secrets.txt\n- a bullet"), "VERDICT: PASS")
    open_pr.open_pr(str(path))
    create = calls[-1]
    lines = create[create.index("--description") + 1:create.index("--work-items")]
    assert lines and not [line for line in lines if line.startswith(("-", "@"))]


class Answers:
    """Stands in for the network: records each request and returns the next answer."""

    def __init__(self, monkeypatch, *answers):
        self.sent, self.answers = [], list(answers)
        monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "not-a-real-token")
        monkeypatch.setattr(hosts.urllib.request, "build_opener", lambda *handlers: self)

    def open(self, request, timeout):
        self.sent.append(request)
        return io.BytesIO(json.dumps(self.answers.pop(0)).encode())


def test_token_replaces_the_cli_for_pull_requests(monkeypatch):
    web = Answers(monkeypatch, {"value": []}, {"pullRequestId": 8})
    monkeypatch.setattr(hosts, "az", lambda *a, **k: pytest.fail("az was called"))
    assert open_pr._azure(hosts.parse(WEB), "factory/x", "main",
                          {"title": "t", "body": "--b", "verdict": "v", "work_item": "9"}).endswith("/pullrequest/8")
    search, create = web.sent
    assert search.full_url.startswith("https://dev.azure.com/acme/My%20Shop/_apis/git/repositories/api/pullrequests?")
    body = json.loads(create.data)
    assert (body["targetRefName"], body["workItemRefs"]) == ("refs/heads/main", [{"id": "9"}])


def test_token_reads_state_and_goes_nowhere_else(monkeypatch):
    web = Answers(monkeypatch, {"status": "active", "reviewers": [], "repository": {"project": {"id": "p1"}}},
                  {"value": [{"status": "approved"}, {"status": "rejected"}]})
    assert hosts.azure_state(WEB + "/pullrequest/12") == "active, 1 check failed"
    assert web.sent[0].full_url.startswith("https://dev.azure.com/acme/My%20Shop/_apis/git/pullrequests/12?")
    assert "CodeReviewId%2Fp1%2F12" in web.sent[1].full_url
    with pytest.raises(RuntimeError):
        hosts.rest("https://example.com/acme", "_apis")
    assert hosts._NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com") is None


def test_addresses_printed_by_the_loop_reach_the_board():
    out = f"ready: abc; pull request: {WEB}/pullrequest/3\nreport: x"
    assert hosts.pr_links("python loop.py --repo r --task t", out, "x") == {WEB + "/pullrequest/3": "api!3"}


def test_token_can_come_from_the_settings_file(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("azure_devops:\n  token: from-file\n", encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    assert hosts.pat() == "from-file"
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "from-env")
    assert hosts.pat() == "from-env"


def test_a_pull_request_does_not_publish_commits_you_kept_here(work):
    path, calls = work
    git(path, "checkout", "-q", "main")
    for name in ("kept-1", "kept-2"):
        (path / name).write_text("x", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-qm", name)
    git(path, "checkout", "-q", "-b", "factory/y")
    (path / "b.txt").write_text("x", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "the task")
    assert hosts.unpushed(str(path)) == 2
    open_pr.mark_ready(str(path), TASK, "VERDICT: PASS")
    with pytest.raises(RuntimeError, match="2 commits of your main that are not on origin yet.*--with-local"):
        open_pr.open_pr(str(path))
    assert not calls and not git(path, "ls-remote", "origin", "factory/y")
    assert open_pr.open_pr(str(path), with_local=True) == WEB + "/pullrequest/5"


def test_a_branch_of_what_is_on_origin_holds_nothing_unpushed(work):
    path, _ = work
    assert hosts.unpushed(str(path)) == 0
    git(path, "branch", "-m", "main", "trunk")                       # no local main at all
    assert hosts.unpushed(str(path)) == 0
