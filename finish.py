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


class Refused(Exception):
    """The task's own finish commands go against the task: no worker can fix that, only whoever wrote it."""


def _out_of_bounds(worktree, task):
    _, scope, secrets = gate.look(worktree, task) if task else ((), (), ())
    return "; ".join([*scope, *(f"looks like a secret: {s}" for s in secrets)])


def finish(worktree: str, title: str, checks: list[str], prepare: list[str] = (), task: dict | None = None) -> tuple[bool, str]:
    """`prepare` commands (version bumps, release builds) run first and may change files. With `task`, what they and the
    checks left is held to the same limits as the worker's own changes: the gate looked before they ran."""
    if not gate.changed_files(worktree):
        return False, "nothing to commit"

    if prepare:
        ok, detail = run_checks(worktree, prepare)
        if not ok:
            return False, detail
        wrong = _out_of_bounds(worktree, task)
        if wrong:
            raise Refused(f"its finish command ({' | '.join(prepare)}) changed what the task does not allow: {wrong}. Add it to "
                          "`allowed` in the task file, or change the command")
    ok, detail = run_checks(worktree, checks)
    if not ok:
        return False, detail
    wrong = _out_of_bounds(worktree, task)
    if wrong:
        return False, f"after the checks ran: {wrong}. The checks must not leave such a file behind"

    files = gate.changed_files(worktree)
    if not files:
        return False, "nothing to commit"
    add = _git(worktree, "add", "-A", "--", *files)
    if add.returncode != 0:
        return False, (add.stdout + add.stderr).strip()
    commit = _git(worktree, "commit", "-m", title, "--", *files)      # and nothing else that was staged meanwhile
    if commit.returncode != 0:
        return False, (commit.stdout + commit.stderr).strip()
    return True, gate.git(worktree, "rev-parse", "HEAD").strip()
