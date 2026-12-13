"""Pushes a task's branch and opens its pull request on GitHub or Azure DevOps:

    python open_pr.py --worktree PATH

Only for a branch loop.py marked ready, unchanged since. It never pushes to the default branch, never forces,
and never approves or merges. If a pull request is already open for the branch, it prints that one."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import gate
import hosts

HERE = os.path.dirname(os.path.abspath(__file__))
READY = os.path.join(HERE, "logs", "ready")   # outside every worktree, so nothing a worker writes can mark itself


def _marker(worktree):
    name = hashlib.sha256(os.path.normcase(os.path.abspath(worktree)).encode()).hexdigest()[:24]
    return os.path.join(READY, name + ".json")


def mark_ready(worktree, task, verdict):
    """Called by loop.py once checks, gate and the final verdict have passed."""
    item = task.get("work_item") or next(iter(re.findall(r"\bAB#(\d+)", task["title"] + "\n" + task["body"])), "")
    os.makedirs(READY, exist_ok=True)
    with open(_marker(worktree), "w", encoding="utf-8") as f:
        json.dump({"commit": hosts.git(worktree, "rev-parse", "HEAD"), "title": task["title"], "body": task["body"],
                   "verdict": verdict, "work_item": item}, f)


def _run(cwd, *cmd):
    r = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=300)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-1000:] or f"{cmd[0]} failed")
    return r.stdout


def _description(ready):
    parts = ["## Task", ready["body"][:900], "## Final review", ready["verdict"][:600]]
    if ready["work_item"]:
        parts.append(f"Related work item: #{ready['work_item']}")
    return "\n\n".join(parts)


def _value(text):
    """`az` reads a leading "-" as an option and a leading "@" as a file to load: a space keeps it plain text."""
    return " " + text if text.startswith(("-", "@")) else text


def open_pr(worktree):
    """Returns the pull request's address. Raises RuntimeError with the reason when it will not or cannot."""
    try:
        with open(_marker(worktree), encoding="utf-8") as f:
            ready = json.load(f)
    except (OSError, ValueError):
        raise RuntimeError("this worktree was not marked ready by loop.py") from None
    if hosts.git(worktree, "rev-parse", "HEAD") != ready["commit"] or gate.changed_files(worktree):
        raise RuntimeError("the worktree changed after it was checked")
    branch = hosts.git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    target = hosts.base_branch(worktree).removeprefix("origin/")
    if branch in ("HEAD", "main", "master", target):
        raise RuntimeError(f"will not push {branch}")
    repo = hosts.repo_of(worktree)
    if not repo:
        raise RuntimeError("origin is neither GitHub nor Azure DevOps")
    _run(worktree, "git", "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
    if repo.host == "github":
        return _github(worktree, repo, branch, target, ready)
    return _azure(worktree, repo, branch, target, ready)


def _github(worktree, repo, branch, target, ready):
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("the GitHub CLI (gh) is not installed")
    found = json.loads(_run(worktree, gh, "pr", "list", "--repo", repo.name, "--head", branch, "--json", "url"))
    if found:
        return found[0]["url"]
    out = _run(worktree, gh, "pr", "create", "--repo", repo.name, "--head", branch, "--base", target,
               "--title", ready["title"], "--body", _description(ready))
    return out.strip().splitlines()[-1]


def _azure(worktree, repo, branch, target, ready):
    where = ["--organization", repo.org, "--project", repo.project, "--repository", repo.repo]
    found = hosts.az("repos", "pr", "list", *where, "--source-branch", branch, "--status", "active")
    if not found:
        lines = [_value(line) for line in _description(ready).splitlines() if line.strip()]  # az joins them
        item = ["--work-items", ready["work_item"]] if ready["work_item"] else []
        found = [hosts.az("repos", "pr", "create", *where, "--source-branch", branch, "--target-branch", target,
                          "--title", _value(ready["title"]), "--description", *lines, *item)]
    return f"{repo.web}/pullrequest/{found[0]['pullRequestId']}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    a = ap.parse_args()
    try:
        print(open_pr(os.path.abspath(a.worktree)))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"no pull request: {exc}")


if __name__ == "__main__":
    main()
