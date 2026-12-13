"""run_loop: fetch, worktree, worker, one review fix round, finish, verdict, report."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import finish  # noqa: E402
import loop  # noqa: E402

TASK = """---
title: Loop demo
allowed: *
checks:
tier: cheap
---
Do the thing.
"""
SLUG = "loop-demo"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    git(seed, "config", "user.email", "t@example.com")
    git(seed, "config", "user.name", "Test")
    (seed / "base.txt").write_text("base\n", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "init")
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "-q", "origin", "main")
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    task = tmp_path / f"{SLUG}.md"
    task.write_text(TASK, encoding="utf-8")
    logs = tmp_path
    monkeypatch.setattr(loop, "LOGS", str(logs))
    monkeypatch.setattr(finish, "finish", lambda *a, **k: (True, "abc"))
    return {"repo": str(repo), "task": str(task), "seed": seed, "logs": logs, "tmp": tmp_path}


def calls():
    return {"worker": [], "review": [], "verdict": []}


def worker_ok(rec):
    def worker(worktree, task_path, tier, notes):
        rec["worker"].append((worktree, task_path, tier, notes))
        Path(worktree, "worker.txt").write_text("x\n", encoding="utf-8")
        return True, "done"
    return worker


def review_text(rec, text):
    def review(worktree):
        rec["review"].append(worktree)
        return text
    return review


def verdict_text(rec, text):
    def verdict(worktree, task, model):
        rec["verdict"].append((worktree, task, model))
        return text
    return verdict


def worktree(env):
    return Path(env["repo"], ".claude", "worktrees", f"factory-{SLUG}")


def reports(env):
    return list(env["logs"].glob(f"loop-{SLUG}-*.md"))


def test_clean_run_is_ready(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert len(rec["worker"]) == 1
    assert rec["worker"][0][3] is None
    assert (worktree(env) / "worker.txt").exists()
    assert git(worktree(env), "branch", "--show-current").stdout.strip() == f"factory/{SLUG}"
    written = reports(env)
    assert len(written) == 1
    text = written[0].read_text(encoding="utf-8")
    assert "ready" in text and "NO FINDINGS" in text and "VERDICT: PASS" in text
    assert f"factory-{SLUG}" in text


def test_worker_failure_retried_once(env):
    rec = calls()

    def failing(worktree_path, task_path, tier, notes):
        rec["worker"].append((worktree_path, task_path, tier, notes))
        return False, "boom"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", failing,
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert "worker" in message
    assert len(rec["worker"]) == 2
    assert rec["worker"][0][3] is None
    notes = rec["worker"][1][3]
    assert notes and "boom" in Path(notes).read_text(encoding="utf-8")
    assert rec["review"] == [] and rec["verdict"] == []
    assert len(reports(env)) == 1


def test_findings_get_one_fix_round(env):
    rec = calls()
    findings = "1. worker.txt: missing newline, fix it"
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, findings), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert len(rec["worker"]) == 2
    notes = rec["worker"][1][3]
    assert notes and findings in Path(notes).read_text(encoding="utf-8")


def test_existing_branch_is_left_alone(env):
    git(env["repo"], "branch", f"factory/{SLUG}")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert "already exists" in message
    assert rec["worker"] == []
    assert not worktree(env).exists()


def _empty_review(worktree_path):
    return ""


def _crashed_review(worktree_path):
    raise RuntimeError("review crashed")


@pytest.mark.parametrize("review", [_empty_review, _crashed_review], ids=["empty", "crash"])
def test_empty_or_crashed_review_blocks(env, review):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review, verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert "review" in message
    assert len(rec["worker"]) == 1
    assert rec["verdict"] == []
    assert len(reports(env)) == 1


@pytest.mark.parametrize("answer", ["VERDICT: FAIL\nmissing tests", "looks good to me",
                                    "Summary\nVERDICT: PASS"])
def test_verdict_without_pass_line_blocks(env, answer):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, answer))
    assert status == "blocked"
    assert answer.splitlines()[0] in message
    assert len(rec["worker"]) == 1
    written = reports(env)
    assert len(written) == 1
    assert answer.splitlines()[-1] in written[0].read_text(encoding="utf-8")


def test_branches_from_origin_main(env):
    (env["seed"] / "new.txt").write_text("new\n", encoding="utf-8")
    git(env["seed"], "add", "-A")
    git(env["seed"], "commit", "-qm", "newer")
    git(env["seed"], "push", "-q", "origin", "main")
    assert git(env["repo"], "rev-parse", "main").stdout.strip() != \
        git(env["seed"], "rev-parse", "main").stdout.strip()
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert (worktree(env) / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert git(worktree(env), "rev-parse", "HEAD").stdout.strip() == \
        git(env["repo"], "rev-parse", "origin/main").stdout.strip()


def test_gate_blocks_review_file_edits(env, monkeypatch):
    task = Path(env["tmp"]) / f"{SLUG}.md"
    task.write_text("""---
title: Loop demo
allowed: worker.txt
checks:
tier: cheap
---
Do the thing.
""", encoding="utf-8")
    finished = []
    monkeypatch.setattr(finish, "finish", lambda *a, **k: finished.append(a) or (True, "abc"))

    def review(worktree_path):
        Path(worktree_path, "evil.txt").write_text("x\n", encoding="utf-8")
        return "NO FINDINGS"

    rec = calls()
    status, message = loop.run_loop(env["repo"], str(task), "cheap", "opus", worker_ok(rec),
                                    review, verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert message.startswith("gate:")
    assert "evil.txt" in message
    assert finished == []
    assert rec["verdict"] == []


def test_result_text_uses_last_result_line_inside_logs(env, monkeypatch):
    early = Path(env["logs"], "early.result.md")
    early.write_text("EARLY", encoding="utf-8")
    late = Path(env["logs"], "late.result.md")
    late.write_text("LATE", encoding="utf-8")
    assert loop._result_text(f"result: {early}\nresult: {late}\n") == "LATE"

    outside = Path(env["tmp"]).parent / "outside.result.md"
    outside.write_text("OUT", encoding="utf-8")
    out = f"result: {late}\nresult: {outside}\n"
    assert loop._result_text(out) == out[-3000:]

    plain = Path(env["logs"], "plain.md")
    plain.write_text("PLAIN", encoding="utf-8")
    out = f"result: {plain}\n"
    assert loop._result_text(out) == out[-3000:]


def test_finish_gets_only_the_task_checks_and_finish_commands(env, monkeypatch):
    task = Path(env["tmp"]) / f"{SLUG}.md"
    task.write_text("""---
title: Loop demo
allowed: *
checks: python -m pytest -q
finish: python bump.py
tier: cheap
---
Do the thing.
""", encoding="utf-8")
    monkeypatch.setattr(loop.gate, "run", lambda worktree_path, t: {"ok": True})
    seen = []
    monkeypatch.setattr(finish, "finish", lambda *a, **k: seen.append(a) or (True, "abc"))
    rec = calls()
    status, message = loop.run_loop(env["repo"], str(task), "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert seen[0][2:] == (["python -m pytest -q"], ["python bump.py"])


def test_missing_task_without_tier_blocks(env):
    rec = calls()
    missing = Path(env["tmp"]) / "missing.md"
    status, message = loop.run_loop(env["repo"], str(missing), None, "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert "task" in message
    assert rec["worker"] == []
    assert len(list(env["logs"].glob("loop-missing-*.md"))) == 1


def test_commit_made_during_the_run_blocks(env):
    rec = calls()

    def committing(worktree_path, task_path, tier, notes):
        Path(worktree_path, "sneaky.txt").write_text("x\n", encoding="utf-8")
        git(worktree_path, "add", "-A")
        git(worktree_path, "commit", "-qm", "sneaky")
        return True, "done"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", committing,
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked"
    assert "committed" in message
    assert rec["verdict"] == []


def test_verdict_diff_ignores_later_commits_on_main(env, monkeypatch):
    rec = calls()
    loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                  review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    wt = worktree(env)
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "work")
    (env["seed"] / "later.txt").write_text("later\n", encoding="utf-8")
    git(env["seed"], "add", "-A")
    git(env["seed"], "commit", "-qm", "later")
    git(env["seed"], "push", "-q", "origin", "main")
    git(wt, "fetch", "-q", "origin")
    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd[0] == "git":
            return real_run(cmd, **kw)
        return subprocess.CompletedProcess(cmd, 0, "VERDICT: PASS", "")

    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    loop.real_verdict(str(wt), {"body": "x"}, "opus")
    diff = (wt / ".agentops" / "change.diff").read_text(encoding="utf-8")
    assert "worker.txt" in diff and "later.txt" not in diff
