"""Lists the worktrees left behind by coding tasks, and removes the ones that are finished.

    python clean_worktrees.py --repo C:/path/to/repo [--base BRANCH]           # each one and why it stays or can go
    python clean_worktrees.py --repo C:/path/to/repo [--base BRANCH] --delete  # remove the ones that can go

A worktree can go when its branch is `factory/<task>`, that task's file says `done` or `cancelled`, the worktree has
nothing but AgentOps' own files uncommitted, and its branch is already part of the base. `--base` defaults like `run_loop`.
The main checkout is never removed.
"""
import argparse
import os
import shutil
import subprocess
import sys

import gate
import hosts
import loop
from taskfile import load_task


def _checked_out(repo):
    """(path, branch) for every worktree the repository lists; branch is "" when detached."""
    out, current = [], {}
    for line in loop._git(repo, "worktree", "list", "--porcelain").splitlines() + [""]:
        if line.strip():
            key, _, value = line.partition(" ")
            current[key] = value
        elif current:
            ref = current.get("branch", "")
            out.append((current["worktree"], ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ""))
            current = {}
    return out


def _is_ancestor(repo, branch, base):
    r = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", branch, base],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode == 0


def _is_agentops_file(name):
    """True when a path is one AgentOps itself leaves in a worktree, per gate.py's ignore rules."""
    name = name.replace("\\", "/")
    return (name in gate.IGNORED or name.startswith(gate.IGNORED_PREFIXES)
            or name.endswith(gate.IGNORED_SUFFIXES) or any(part in name for part in gate.IGNORED_PARTS))


def _reason(repo, path, branch, base, is_main=False):
    """Why a worktree has to stay, or "" when it can go. The first reason that applies wins."""
    if is_main:
        return "main checkout"
    if not branch.startswith("factory/"):
        return "not a factory branch"
    owner = loop._branch_note(repo, branch, "Task")
    if not owner:
        return "no task note"
    if not os.path.isfile(owner):
        return f"task file is missing: {owner}"
    try:
        status = load_task(owner)["status"]
    except (OSError, UnicodeDecodeError, ValueError):
        return f"task file cannot be read: {owner}"
    if status not in ("done", "cancelled"):
        return f"task is {status or 'not started'}"
    if not os.path.isdir(path):
        return "folder is missing"
    if gate.changed_files(path):
        return "uncommitted changes"
    if not _is_ancestor(repo, branch, base):
        return f"not merged into {base}"
    return ""


def worktrees(repo, base=None):
    """(path, branch, reason) for each worktree; an empty reason means it can go. Changes nothing."""
    repo = os.path.abspath(repo)
    base = base or (hosts.base_branch(repo) if loop._has_origin(repo)
                    else loop._git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip())
    return [(path, branch, _reason(repo, path, branch, base, i == 0))
            for i, (path, branch) in enumerate(_checked_out(repo))]


def _remove_files(path):
    """Delete the untracked files AgentOps itself put in a worktree, so git will let go of it. Deletes nothing, and
    returns False, when the worktree has any other change or a modified tracked file."""
    ok, out = _git(path, "-c", "core.quotePath=false", "status", "--porcelain", "-uall")
    if not ok:
        print(f"could not read the status of {path}: {out}", file=sys.stderr)
        return False
    entries = []
    for line in out.splitlines():
        name = line[3:].strip()
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        entries.append((line[:2], name.strip('"')))
    for status, name in entries:
        if not _is_agentops_file(name):
            print(f"not removing {path}: it has a change that is not AgentOps' own: {name}", file=sys.stderr)
            return False
        if status != "??":                  # tracked: deleting it would only leave a pending deletion behind
            print(f"not removing {path}: its tracked AgentOps file {name} is modified", file=sys.stderr)
            return False
    for _, name in entries:
        target = os.path.join(path, name)
        try:
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target)
            else:
                os.remove(target)
        except OSError as exc:
            print(f"could not delete {target}: {exc}", file=sys.stderr)
            return False
    return True


def _git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return r.returncode == 0, (r.stderr or r.stdout).strip("\r\n")


def remove(repo, entries):
    """Remove each worktree that can go and its branch. Returns 1 when one was refused, else 0."""
    repo = os.path.abspath(repo)
    refused = False
    for path, branch, reason in entries:
        if reason:
            continue
        ok, detail = _git(repo, "worktree", "remove", path)
        if not ok:                              # git refuses over AgentOps' own files: take them out and try once more
            if not _remove_files(path):
                print(f"could not remove the worktree {path}: {detail}", file=sys.stderr)
                refused = True
                continue
            ok, detail = _git(repo, "worktree", "remove", path)
        if not ok:
            print(f"could not remove the worktree {path}: {detail}", file=sys.stderr)
            refused = True
            continue
        ok, detail = _git(repo, "branch", "-d", branch)
        if not ok:
            print(f"could not delete the branch {branch}: {detail}", file=sys.stderr)
            refused = True
    return 1 if refused else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="List the worktrees left by coding tasks, and remove the finished ones.")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--base")
    ap.add_argument("--delete", action="store_true")
    a = ap.parse_args(argv)
    if a.base and not loop._ref_exists(a.repo, a.base):
        print(f"no such base branch: {a.base}", file=sys.stderr)
        return 1
    entries = worktrees(a.repo, a.base)
    for path, branch, reason in entries:
        print(f"{path} [{branch or 'detached'}] {reason or 'can go'}")
    return remove(a.repo, entries) if a.delete else 0


if __name__ == "__main__":
    sys.exit(main())
