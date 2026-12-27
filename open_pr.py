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


def waiting(worktree):
    """True for a branch marked ready that was neither merged on the dashboard nor given a pull request from here."""
    try:
        with open(_marker(worktree), encoding="utf-8") as f:
            found = json.load(f)
        return not (found.get("pull_request") or found.get("merged"))
    except (OSError, ValueError, AttributeError):
        return False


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


def open_pr(worktree, with_local=False):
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
    kept = 0 if with_local else hosts.unpushed(worktree)
    if kept:
        raise RuntimeError(f"it would also publish {kept} commit{'s' * (kept != 1)} of your {target} that are not on origin yet. Push "
                           f"{target} first, or publish them with it: python open_pr.py --with-local --worktree {worktree}")
    repo = hosts.repo_of(worktree)
    if not repo:
        raise RuntimeError("origin is neither GitHub nor Azure DevOps")
    _run(worktree, "git", "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
    url = (_github(worktree, repo, branch, target, ready) if repo.host == "github"
           else _azure(repo, branch, target, ready))
    try:
        with open(_marker(worktree), "w", encoding="utf-8") as f:
            json.dump(dict(ready, pull_request=url), f)          # so the dashboard stops asking for it
    except OSError as exc:
        print(f"open_pr: {exc}", file=sys.stderr)
    return url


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


def _azure(repo, branch, target, ready):
    number = hosts.find_pr(repo, branch) or hosts.create_pr(repo, branch, target, ready["title"],
                                                           _description(ready), ready["work_item"])
    return f"{repo.web}/pullrequest/{number}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--with-local", action="store_true", help="also publish the commits of your own main that this branch starts from")
    a = ap.parse_args()
    try:
        print(open_pr(os.path.abspath(a.worktree), a.with_local))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"no pull request: {exc}")


if __name__ == "__main__":
    main()
