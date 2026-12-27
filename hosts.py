"""Code hosts: GitHub and Azure DevOps (Azure Repos with Git). Which one is read from a repository's origin address.
Azure DevOps is called directly when AZURE_DEVOPS_EXT_PAT holds a personal access token, else through `az`.
GitHub goes through `gh`. Nothing here stores a token."""
import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import namedtuple

import config

# web: the repository's page. org: the Azure organisation's address ("" on GitHub)
Repo = namedtuple("Repo", "host name web org project repo")
AZURE_REMOTES = (
    r"(?:https://(?:[^@/]+@)?dev\.azure\.com/|git@ssh\.dev\.azure\.com:v3/)(?P<org>[^/]+)/(?!_git/)(?P<project>[^/]+)/(?:_git/)?(?P<repo>[^/]+?)",
    r"https://(?:[^@/]+@)?dev\.azure\.com/(?P<org>[^/]+)/_git/(?P<repo>[^/]+?)",
    r"https://(?:[^@/]+@)?(?P<org>[\w-]+)\.visualstudio\.com/(?:DefaultCollection/)?(?:(?P<project>[^/]+)/)?_git/(?P<repo>[^/]+?)",
)
STATES = {}   # pull request url -> (when asked, label)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def parse(url):
    """The Repo behind a remote address, else None."""
    url = url.strip().rstrip("/")
    found = re.fullmatch(r"(?:https://(?:[^@/]+@)?|ssh://git@|git@)github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?", url)
    if found:
        return Repo("github", found[1], f"https://github.com/{found[1]}", "", "", found[1].split("/")[1])
    for pattern in AZURE_REMOTES:
        found = re.fullmatch(pattern, url)
        if found:
            parts = {k: urllib.parse.unquote(v) for k, v in found.groupdict().items() if v}
            org, repo = parts["org"], parts["repo"]
            project = parts.get("project", repo)        # the short form: project and repository share a name
            web = "https://dev.azure.com/" + "/".join(urllib.parse.quote(p) for p in (org, project, "_git", repo))
            return Repo("azure", repo, web, f"https://dev.azure.com/{urllib.parse.quote(org)}", project, repo)


def git(cwd, *args):
    try:
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", check=False, timeout=10, creationflags=NO_WINDOW).stdout.strip()
    except (OSError, subprocess.SubprocessError, TypeError):
        return ""


REPOS = {}   # folder -> Repo or None


def repo_of(cwd):
    if cwd not in REPOS:
        REPOS[cwd] = parse(git(cwd, "remote", "get-url", "origin"))
    return REPOS[cwd]


def base_branch(cwd):
    """The remote's default branch, as origin/<name>."""
    return git(cwd, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "origin/main"


def unpushed(cwd):
    """How many commits of the local default branch this branch holds that origin does not have yet."""
    remote = base_branch(cwd)
    local = "refs/heads/" + remote.removeprefix("origin/")
    if not git(cwd, "rev-parse", "--verify", "--quiet", local):
        return 0
    count = lambda *without: int(git(cwd, "rev-list", "--count", "HEAD", f"^{remote}", *without) or 0)
    return count() - count(f"^{local}")


def work_item_url(repo, number):
    if repo.host == "azure":
        return f"{repo.org}/{urllib.parse.quote(repo.project)}/_workitems/edit/{number}"
    return f"{repo.web}/issues/{number}"


def az(*args, cwd=None):
    """Runs the Azure CLI and returns its JSON. `az` is a .cmd file on Windows, so cmd.exe reads the arguments:
    the characters it would act on are removed, because titles and descriptions come from files and models."""
    exe = shutil.which("az")
    if not exe:
        raise RuntimeError("put a personal access token in ~/.agentops/config.yaml (azure_devops.token), or install the Azure CLI and run `az login`")
    clean = [re.sub(r'[&|<>^%!"\r\n]+', " ", str(a)) for a in args]
    r = subprocess.run([exe, *clean, "--output", "json"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-1000:] or "az failed")
    return json.loads(r.stdout or "null")


def may_open_pr(command):
    return " pr " in command or "open_pr.py" in command or "loop.py" in command


def pr_links(command, output, cwd):
    """{url: label} for the pull requests a shell command created or showed."""
    if "open_pr.py" in command or "loop.py" in command:       # they print the address itself
        found = re.findall(r"(https://github\.com/[\w.-]+/([\w.-]+)/pull/(\d+))", output)
        links = {url: f"{name}#{number}" for url, name, number in found}
        for url, name, number in re.findall(r"(https://dev\.azure\.com/\S+?/_git/([^/\s]+)/pullrequest/(\d+))", output):
            links[url] = f"{urllib.parse.unquote(name)}!{number}"
        return links
    if re.search(r"\bgh pr create\b", command):
        return {m[0]: f"{m[1]}#{m[2]}" for m in re.finditer(r"https://github\.com/[\w.-]+/([\w.-]+)/pull/(\d+)", output)}
    repo = re.search(r"\baz repos pr (?:create|show)\b", command) and repo_of(cwd)
    number = repo and repo.host == "azure" and re.search(r'"pullRequestId":\s*(\d+)', output)
    return {f"{repo.web}/pullrequest/{number[1]}": f"{repo.name}!{number[1]}"} if number else {}


def pat():
    """The Azure DevOps token: the environment variable wins over the settings file."""
    return os.environ.get("AZURE_DEVOPS_EXT_PAT") or config.load()["azure_token"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None            # a redirect would carry the token to wherever it points


def rest(org, path, body=None, version="7.1", **query):
    """One Azure DevOps REST call. `org` is always https://dev.azure.com/<name>, the only host that gets the token."""
    if not org.startswith("https://dev.azure.com/"):
        raise RuntimeError("not an Azure DevOps address")
    query["api-version"] = version
    request = urllib.request.Request(
        f"{org}/{path}?{urllib.parse.urlencode(query)}", data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Basic " + base64.b64encode(f":{pat()}".encode()).decode(),
                 "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=60) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"Azure DevOps refused the request ({exc.code}): {detail}") from None
    except ValueError:         # a sign-in page instead of data
        raise RuntimeError("Azure DevOps did not accept the token: check azure_devops.token in ~/.agentops/config.yaml") from None


def _project(repo):
    return urllib.parse.quote(repo.project, safe="")


def _repo_api(repo, what):
    return f"{_project(repo)}/_apis/git/repositories/{urllib.parse.quote(repo.repo, safe='')}/{what}"


def _az_where(repo):
    return ["--organization", repo.org, "--project", repo.project, "--repository", repo.repo]


def find_pr(repo, branch):
    """The number of the active Azure pull request for the branch, else None."""
    if pat():
        found = rest(repo.org, _repo_api(repo, "pullrequests"), **{
            "searchCriteria.sourceRefName": f"refs/heads/{branch}", "searchCriteria.status": "active"})["value"]
    else:
        found = az("repos", "pr", "list", *_az_where(repo), "--source-branch", branch, "--status", "active")
    return found[0]["pullRequestId"] if found else None


def _value(text):
    """`az` reads a leading "-" as an option and a leading "@" as a file to load: a space keeps it plain text."""
    return " " + text if text.startswith(("-", "@")) else text


def create_pr(repo, branch, target, title, description, work_item=""):
    """Opens the Azure pull request and returns its number."""
    if pat():
        body = {"sourceRefName": f"refs/heads/{branch}", "targetRefName": f"refs/heads/{target}",
                "title": title[:400], "description": description[:4000]}
        if work_item:
            body["workItemRefs"] = [{"id": work_item}]
        return rest(repo.org, _repo_api(repo, "pullrequests"), body)["pullRequestId"]
    lines = [_value(line) for line in description.splitlines() if line.strip()]      # az joins them with newlines
    item = ["--work-items", work_item] if work_item else []
    return az("repos", "pr", "create", *_az_where(repo), "--source-branch", branch, "--target-branch", target,
              "--title", _value(title), "--description", *lines, *item)["pullRequestId"]


def azure_state(url):
    """'active, 1 approved, 1 check failed' for an Azure DevOps pull request."""
    found = re.fullmatch(r"(https://dev\.azure\.com/[^/]+)/([^/]+)/(?:.+/)?pullrequest/(\d+)", url)
    org, project_path, number = found[1], found[2], found[3]
    pr = (rest(org, f"{project_path}/_apis/git/pullrequests/{number}") if pat()
          else az("repos", "pr", "show", "--id", number, "--organization", org))
    votes = [r.get("vote", 0) for r in pr.get("reviewers") or []]
    words = ["draft" if pr.get("isDraft") else str(pr.get("status", "?"))]
    words += [f"{sum(v > 0 for v in votes)} approved"] * any(v > 0 for v in votes)
    words += [f"{sum(v < 0 for v in votes)} waiting or rejected"] * any(v < 0 for v in votes)
    if pr.get("status") == "active":
        if pat():
            project = pr["repository"]["project"]["id"]
            checks = rest(org, f"{project}/_apis/policy/evaluations", version="7.1-preview.1",
                          artifactId=f"vstfs:///CodeReview/CodeReviewId/{project}/{number}")["value"]
        else:
            checks = az("repos", "pr", "policy", "list", "--id", number, "--organization", org) or []
        failed = sum(c.get("status") in ("rejected", "broken") for c in checks)
        running = sum(c.get("status") in ("running", "queued") for c in checks)
        words += [f"{failed} check{'s' * (failed > 1)} failed"] * bool(failed) + [f"{running} running"] * bool(running)
    return ", ".join(words)


def pr_state(url, every=60):
    """The last known state, refreshed in the background so the board never waits. "" when unknown."""
    if not url.startswith("https://dev.azure.com/") or not (pat() or shutil.which("az")):
        return ""
    asked, label = STATES.get(url, (0, ""))
    if time.time() - asked > every:
        STATES[url] = (time.time(), label)

        def refresh():
            try:
                STATES[url] = (time.time(), azure_state(url))
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, AttributeError, KeyError, TypeError):
                STATES[url] = (time.time(), "")

        threading.Thread(target=refresh, daemon=True).start()
    return label


def repositories(folder=None):
    """Names of the repositories in the Azure DevOps project the folder belongs to."""
    repo = repo_of(folder or os.getcwd())
    if not repo or repo.host != "azure":
        raise RuntimeError("this folder's origin is not in Azure DevOps")
    found = (rest(repo.org, f"{_project(repo)}/_apis/git/repositories")["value"] if pat()
             else az("repos", "list", "--organization", repo.org, "--project", repo.project))
    return [r["name"] for r in found]


if __name__ == "__main__":
    print("\n".join(repositories()))
