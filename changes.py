"""Finished changes on the dashboard: what a checked branch changes, and merging it into the branch the project has checked out.

Merging happens only on the user's click, only for a commit loop.py marked ready, and stays on this computer: nothing is pushed.
It never overwrites work that is not committed, and a merge that clashes is not started."""
import json
import os
import subprocess
import sys
import time

import gate
import hosts
import open_pr

MOST = 400_000                                    # characters of a change that are shown
_SEEN = {}                                        # (folder, commit) -> (when asked, the branches that hold it)
TTL = 20                                          # seconds: the page asks every 2


def _run(folder, *args):
    return subprocess.run(["git", "-C", folder, "-c", "core.quotepath=off", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, timeout=120, creationflags=hosts.NO_WINDOW)


def _trees(folder):
    """[{"worktree", "HEAD", "branch"}] of a project, its own folder first."""
    out, now = [], {}
    for line in [*hosts.git(folder, "worktree", "list", "--porcelain").splitlines(), ""]:
        key, _, value = line.partition(" ")
        if key:
            now[key] = value.removeprefix("refs/heads/")
        elif now:
            out.append(now)
            now = {}
    return out


def _marker(worktree):
    try:
        with open(open_pr._marker(worktree), encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) and found.get("commit") else None
    except (OSError, ValueError):
        return None


def _holders(folder, commit):
    """The branches that already hold this commit."""
    now = time.time()
    when, found = _SEEN.get((folder, commit), (0, None))
    if now - when > TTL:
        found = set(hosts.git(folder, "for-each-ref", "--contains", commit, "--format=%(refname:lstrip=2)", "refs/heads").splitlines())
        _SEEN[folder, commit] = now, found
    return found


def open_here(worktree):
    """False when the branch the project has checked out already holds this ready change, such as after a merge by hand."""
    ready, trees = _marker(worktree), _trees(worktree)
    return bool(ready and trees) and trees[0].get("branch", "") not in _holders(trees[0]["worktree"], ready["commit"])


def listing(repos):
    """Every ready change that is not merged yet, newest first. One that a later change holds too is left to that one."""
    out = []
    for name, entry in (repos or {}).items():
        trees = _trees(entry["path"]) if os.path.isdir(entry["path"]) else []
        if not trees:
            continue
        folder, into, found = trees[0]["worktree"], trees[0].get("branch", ""), []
        for tree in trees[1:]:
            ready = _marker(tree["worktree"])
            if not ready or not tree.get("branch") or not os.path.isdir(tree["worktree"]):
                continue
            path = open_pr._marker(tree["worktree"])
            found.append({"id": os.path.splitext(os.path.basename(path))[0], "repo": name, "title": str(ready.get("title") or tree["branch"]),
                          "branch": tree["branch"], "into": into, "commit": ready["commit"], "when": os.path.getmtime(path),
                          "pull_request": str(ready.get("pull_request") or ""), "worktree": tree["worktree"], "folder": folder,
                          "head": tree.get("HEAD", ""), "verdict": str(ready.get("verdict") or "")})
        branches = {f["branch"] for f in found}
        for item in found:
            held = _holders(folder, item["commit"])
            if into in held or held & (branches - {item["branch"]}):
                continue
            item["stale"] = _stale(item)
            item["can_pr"] = not item["pull_request"] and hosts.repo_of(item["worktree"]) is not None
            out.append(item)
    return sorted(out, key=lambda i: i["when"], reverse=True)


def _stale(item):
    head = hosts.git(item["worktree"], "rev-parse", "HEAD")
    return "" if head == item["commit"] and not gate.changed_files(item["worktree"]) else "the branch was changed after it was checked"


def _clashes(folder, commit):
    """Files that both sides changed in the same place. Git tries it without touching any file."""
    done = _run(folder, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", "HEAD", commit)
    return sorted({n for n in done.stdout.split("\0")[1:] if n}) if done.returncode == 1 else []


def view(item):
    """{"files": [{"path", "added", "deleted", "patch"}], "cut", "clashes", "verdict"}: what merging would bring."""
    folder, commit = item["folder"], item["commit"]
    base = hosts.git(folder, "merge-base", "HEAD", commit)
    if not base:
        raise ValueError("this change and the project have no common start")
    numbers = _run(folder, "diff", "--no-renames", "--no-ext-diff", "--numstat", "-z", base, commit).stdout
    patch = "\n" + _run(folder, "diff", "--no-renames", "--no-ext-diff", "--no-color", base, commit).stdout
    parts, files, left = patch.split("\ndiff --git ")[1:], [], MOST
    for i, line in enumerate(n for n in numbers.split("\0") if n):
        added, deleted, path = line.split("\t", 2)
        lines = parts[i].split("\n") if i < len(parts) else []
        start = next((n for n, text in enumerate(lines) if text.startswith("@@")), None)      # the lines above only name the file again
        text = "\n".join(lines[start:]).rstrip("\n") if start is not None else ""
        files.append({"path": path, "added": int(added) if added != "-" else None, "deleted": int(deleted) if deleted != "-" else None,
                      "patch": text[:max(left, 0)], "cut": len(text) > max(left, 0)})
        left -= len(text)
    return {"files": files, "cut": any(f["cut"] for f in files), "clashes": _clashes(folder, commit), "verdict": item["verdict"]}


def merge(item):
    """Merges the change into the branch the page named. Raises ValueError with the reason, and then nothing has changed."""
    folder, into = item["folder"], item["into"]
    if not into:
        raise ValueError("the project's folder has no branch checked out: switch to the one you want first")
    now = hosts.git(folder, "symbolic-ref", "--short", "-q", "HEAD")
    if now != into:
        raise ValueError(f"the project is now on {now or 'no branch'}, not on {into}: look at the change again")
    if _stale(item):
        raise ValueError("the branch was changed after it was checked, so it is not merged here")
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        path = hosts.git(folder, "rev-parse", "--git-path", name)
        if os.path.exists(path if os.path.isabs(path) else os.path.join(folder, path)):
            raise ValueError("the project's folder is in the middle of an unfinished merge or rebase: finish that first")
    clashes = _clashes(folder, item["commit"])
    if clashes:
        raise ValueError(f"it clashes with {into} in {', '.join(clashes[:5])}: make it fit first")
    done = _run(folder, "merge", "-m", f"Merge branch '{item['branch']}'", item["commit"])      # what was checked, whatever the branch does
    if done.returncode:
        if hosts.git(folder, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            _run(folder, "merge", "--abort")
        raise ValueError("not merged: " + " ".join((done.stderr or done.stdout).split())[-500:])
    _SEEN.clear()
    ready = _marker(item["worktree"])
    if ready:
        with open(open_pr._marker(item["worktree"]), "w", encoding="utf-8") as f:
            json.dump(dict(ready, merged=time.time()), f)
    return f"merged into {into}; nothing was pushed"


def show_folder(path):
    """Opens a folder in the computer's file manager."""
    if os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
