"""Code hosts: GitHub and Azure DevOps (Azure Repos with Git). Which one is read from a repository's origin address.
Sign-in is the user's own `gh` or `az login`; nothing here stores a token."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from collections import namedtuple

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


def work_item_url(repo, number):
    if repo.host == "azure":
        return f"{repo.org}/{urllib.parse.quote(repo.project)}/_workitems/edit/{number}"
    return f"{repo.web}/issues/{number}"


def az(*args, cwd=None):
    """Runs the Azure CLI and returns its JSON. `az` is a .cmd file on Windows, so cmd.exe reads the arguments:
    the characters it would act on are removed, because titles and descriptions come from files and models."""
    exe = shutil.which("az")
    if not exe:
        raise RuntimeError("the Azure CLI (az) is not installed: see https://aka.ms/azure-cli, then `az login`")
    clean = [re.sub(r'[&|<>^%!"\r\n]+', " ", str(a)) for a in args]
    r = subprocess.run([exe, *clean, "--output", "json"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-1000:] or "az failed")
    return json.loads(r.stdout or "null")


def pr_links(command, output, cwd):
    """{url: label} for the pull requests a shell command created or showed."""
    if re.search(r"\bgh pr create\b", command):
        return {m[0]: f"{m[1]}#{m[2]}" for m in re.finditer(r"https://github\.com/[\w.-]+/([\w.-]+)/pull/(\d+)", output)}
    repo = re.search(r"\baz repos pr (?:create|show)\b", command) and repo_of(cwd)
    number = repo and repo.host == "azure" and re.search(r'"pullRequestId":\s*(\d+)', output)
    return {f"{repo.web}/pullrequest/{number[1]}": f"{repo.name}!{number[1]}"} if number else {}


def azure_state(url):
    """'active, 1 approved, 1 check failed' for an Azure DevOps pull request."""
    found = re.fullmatch(r"(https://dev\.azure\.com/[^/]+)/.+/pullrequest/(\d+)", url)
    pr = az("repos", "pr", "show", "--id", found[2], "--organization", found[1])
    votes = [r.get("vote", 0) for r in pr.get("reviewers") or []]
    words = ["draft" if pr.get("isDraft") else str(pr.get("status", "?"))]
    words += [f"{sum(v > 0 for v in votes)} approved"] * any(v > 0 for v in votes)
    words += [f"{sum(v < 0 for v in votes)} waiting or rejected"] * any(v < 0 for v in votes)
    if pr.get("status") == "active":
        checks = az("repos", "pr", "policy", "list", "--id", found[2], "--organization", found[1]) or []
        failed = sum(c.get("status") in ("rejected", "broken") for c in checks)
        running = sum(c.get("status") in ("running", "queued") for c in checks)
        words += [f"{failed} check{'s' * (failed > 1)} failed"] * bool(failed) + [f"{running} running"] * bool(running)
    return ", ".join(words)


def pr_state(url, every=60):
    """The last known state, refreshed in the background so the board never waits. "" when unknown."""
    if not url.startswith("https://dev.azure.com/") or not shutil.which("az"):
        return ""
    asked, label = STATES.get(url, (0, ""))
    if time.time() - asked > every:
        STATES[url] = (time.time(), label)

        def refresh():
            try:
                STATES[url] = (time.time(), azure_state(url))
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, AttributeError, TypeError):
                STATES[url] = (time.time(), "")

        threading.Thread(target=refresh, daemon=True).start()
    return label


def repositories(folder=None):
    """Names of the repositories in the Azure DevOps project the folder belongs to."""
    repo = repo_of(folder or os.getcwd())
    if not repo or repo.host != "azure":
        raise RuntimeError("this folder's origin is not in Azure DevOps")
    return [r["name"] for r in az("repos", "list", "--organization", repo.org, "--project", repo.project)]


if __name__ == "__main__":
    print("\n".join(repositories()))
