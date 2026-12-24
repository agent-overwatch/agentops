"""Checks and commit for a worker's worktree, without a model."""
import subprocess

import gate

def _tail(out):
    return "\n".join((out or "").strip().splitlines()[-25:])


def _git(worktree, *args):
    return subprocess.run(["git", "-C", worktree, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=gate.safe_env())


def run_checks(worktree, commands):
    """(True, "") or (False, the command that failed and the end of what it printed)."""
    for cmd in commands:
        try:
            r = subprocess.run(cmd, shell=True, cwd=worktree, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=900, env=gate.safe_env())
        except subprocess.TimeoutExpired:
            return False, cmd + "\ntimed out after 900 s"
        if r.returncode != 0:
            return False, cmd + "\n" + _tail(r.stdout + r.stderr)
    return True, ""


def finish(worktree: str, title: str, checks: list[str], prepare: list[str] = ()) -> tuple[bool, str]:
    """`prepare` commands (version bumps, release builds) run first and may change files."""
    if not gate.changed_files(worktree):
        return False, "nothing to commit"

    ok, detail = run_checks(worktree, [*prepare, *checks])
    if not ok:
        return False, detail

    files = gate.changed_files(worktree)
    if not files:
        return False, "nothing to commit"
    add = _git(worktree, "add", "-A", "--", *files)
    if add.returncode != 0:
        return False, (add.stdout + add.stderr).strip()
    commit = _git(worktree, "commit", "-m", title)
    if commit.returncode != 0:
        return False, (commit.stdout + commit.stderr).strip()
    return True, gate.git(worktree, "rev-parse", "HEAD").strip()
