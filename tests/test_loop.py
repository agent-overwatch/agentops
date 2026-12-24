"""run_loop: fetch, worktree, worker, one review fix round, finish, verdict, report."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import finish  # noqa: E402
import loop  # noqa: E402
import taskfile  # noqa: E402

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


def test_report_names_the_repo_and_task(env):
    rec = calls()
    loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                  review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: FAIL\nQUESTION: which layout?"))
    text = reports(env)[0].read_text(encoding="utf-8")
    assert f"- repo: `{os.path.abspath(env['repo'])}`" in text
    assert f"- task: `{os.path.abspath(env['task'])}`" in text


def test_resume_continues_in_the_same_worktree_with_the_answer(env):
    rec = calls()
    status, _ = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                              review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: FAIL\nQUESTION: which?"))
    assert status == "blocked"
    answer = Path(env["tmp"]) / "answer.md"
    answer.write_text("Use the sidebar layout.", encoding="utf-8")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    resume_notes=str(answer))
    assert status == "ready", message
    assert rec["worker"][0][0] == str(worktree(env)) and rec["worker"][0][3] == str(answer)
    assert "**ready**" in max(reports(env)).read_text(encoding="utf-8")


def test_resume_refuses_without_a_worktree(env):
    rec = calls()
    answer = Path(env["tmp"]) / "answer.md"
    answer.write_text("x", encoding="utf-8")
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    resume_notes=str(answer))
    assert status == "blocked" and "nothing to resume" in message
    assert rec["worker"] == []


def test_resume_still_catches_a_commit_made_during_the_run(env):
    rec = calls()
    loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                  review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: FAIL"))
    answer = Path(env["tmp"]) / "answer.md"
    answer.write_text("x", encoding="utf-8")

    def committing(worktree_path, task_path, tier, notes):
        git(worktree_path, "add", "-A")
        git(worktree_path, "commit", "-qm", "sneaky")
        return True, "done"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", committing,
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    resume_notes=str(answer))
    assert status == "blocked" and "committed" in message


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


def local_repo(tmp_path):
    repo = tmp_path / "local"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def local_env(tmp_path, monkeypatch):
    repo = local_repo(tmp_path)
    task = tmp_path / "local-task.md"
    task.write_text(TASK, encoding="utf-8")
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(finish, "finish", lambda *a, **k: (True, "abc"))
    return repo, task


def test_no_remote_branches_from_the_checked_out_branch(tmp_path, monkeypatch):
    repo, task = local_env(tmp_path, monkeypatch)
    rec = calls()
    status, message = loop.run_loop(str(repo), str(task), "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    wt = repo / ".claude" / "worktrees" / "factory-local-task"
    assert git(wt, "rev-parse", "HEAD").stdout == git(repo, "rev-parse", "main").stdout
    assert loop.START == "main"


def test_no_remote_branches_from_the_given_base(tmp_path, monkeypatch):
    repo, task = local_env(tmp_path, monkeypatch)
    git(repo, "branch", "dev")
    rec = calls()
    status, message = loop.run_loop(str(repo), str(task), "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    base="dev")
    assert status == "ready", message
    wt = repo / ".claude" / "worktrees" / "factory-local-task"
    assert git(wt, "rev-parse", "HEAD").stdout == git(repo, "rev-parse", "dev").stdout
    assert loop.START == "dev"


def test_unknown_base_is_blocked(tmp_path, monkeypatch):
    repo, task = local_env(tmp_path, monkeypatch)
    rec = calls()
    status, message = loop.run_loop(str(repo), str(task), "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    base="not-a-branch")
    assert status == "blocked"
    assert "base" in message
    assert rec["worker"] == []
    assert not (repo / ".claude" / "worktrees" / "factory-local-task").exists()


def test_base_replaces_origin_main_when_the_remote_exists(env):
    git(env["seed"], "checkout", "-q", "-b", "dev")
    (env["seed"] / "dev.txt").write_text("dev\n", encoding="utf-8")
    git(env["seed"], "add", "-A")
    git(env["seed"], "commit", "-qm", "dev")
    git(env["seed"], "push", "-q", "origin", "dev")
    git(env["seed"], "checkout", "-q", "main")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"),
                                    base="origin/dev")
    assert status == "ready", message
    assert (worktree(env) / "dev.txt").exists()
    assert git(worktree(env), "rev-parse", "HEAD").stdout == git(env["repo"], "rev-parse", "origin/dev").stdout
    assert loop.START == "origin/dev"


def test_review_gets_the_given_base(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        os.makedirs(tmp_path / ".agentops", exist_ok=True)
        (tmp_path / ".agentops" / "REVIEW.md").write_text("NO FINDINGS", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    assert loop.real_review(str(tmp_path), "dev") == "NO FINDINGS"
    assert seen[0][-1] == "dev" and "--base" in seen[0]


class FakeProc:
    def __init__(self, pid, returncode=None, output=""):
        self.pid = pid
        self.returncode = returncode
        self.output = output

    def poll(self):
        return self.returncode

    def communicate(self):
        return self.output, ""

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


def watch_repo(tmp_path):
    repo = tmp_path / "watchrepo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "tasks").mkdir()
    return repo


def put(repo, name, text):
    path = repo / "tasks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def spawner(started):
    def spawn(cmd, env):
        started.append((cmd, env))
        return FakeProc(pid=1000 + len(started))
    return spawn


def started_tasks(started):
    return [Path(cmd[cmd.index("--task") + 1]).name for cmd, _ in started]


def test_watcher_starts_only_todo_files(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "none.md", "---\ntitle: None\n---\nbody\n")
    for status in ("done", "blocked", "cancelled"):
        put(repo, f"{status}.md", f"---\ntitle: X\nstatus: {status}\n---\nbody\n")
    started = []
    children = loop.watch_once({"r": str(repo)}, {}, 2, spawner(started))
    assert started == [] and children == {}


def test_after_waits_until_the_other_file_is_done(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nbody\n")
    put(repo, "b.md", "---\ntitle: B\nstatus: todo\nafter: a\n---\nbody\n")
    started = []
    children = loop.watch_once({"r": str(repo)}, {}, 2, spawner(started))
    assert started_tasks(started) == ["a.md"]
    assert taskfile.load_task(str(repo / "tasks" / "b.md"))["status"] == "todo"
    taskfile.set_status(str(repo / "tasks" / "a.md"), "done")
    loop.watch_once({"r": str(repo)}, children, 2, spawner(started))
    assert started_tasks(started) == ["a.md", "b.md"]


def test_missing_after_file_blocks_without_running(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "b.md", "---\ntitle: B\nstatus: todo\nafter: a\n---\nbody\n")
    started = []
    loop.watch_once({"r": str(repo)}, {}, 2, spawner(started))
    assert started == []
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and "a" in task["reason"]


def test_max_running_is_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    for name in "abc":
        put(repo, f"{name}.md", f"---\ntitle: {name}\nstatus: todo\n---\nbody\n")
    started = []
    loop.watch_once({"r": str(repo)}, {}, 1, spawner(started))
    assert started_tasks(started) == ["a.md"]


def test_files_are_found_in_each_repository_and_the_loop_gets_that_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    one, two = watch_repo(tmp_path), tmp_path / "second"
    subprocess.run(["git", "init", "-q", "-b", "main", str(two)], check=True)
    put(one, "one.md", "---\ntitle: One\nstatus: todo\n---\nbody\n")
    put(two, "two.md", "---\ntitle: Two\nstatus: todo\n---\nbody\n")
    started = []
    loop.watch_once({"one": str(one), "two": str(two)}, {}, 2, spawner(started))
    got = {(cmd[cmd.index("--repo") + 1], cmd[cmd.index("--task") + 1]) for cmd, _ in started}
    assert got == {(str(one), str(one / "tasks" / "one.md")), (str(two), str(two / "tasks" / "two.md"))}


def test_watcher_skips_a_path_that_is_not_a_git_repository(tmp_path, capsys):
    assert loop.watcher_repos({"repos": {"no": str(tmp_path)}}) == {}
    assert "not a git repository" in capsys.readouterr().err


def test_exit_zero_marks_done_and_records_the_report(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nbody\n")
    children = loop.watch_once({"r": str(repo)}, {}, 2, spawner([]))
    proc = children[str(path)][1]
    proc.returncode = 0
    proc.output = "ready: ok\nreport: C:/logs/loop-a.md\n"
    loop.watch_once({"r": str(repo)}, children, 2, spawner([]))
    task = taskfile.load_task(str(path))
    assert (task["status"], task["result"], task["pid"]) == ("done", "C:/logs/loop-a.md", "")
    assert task["reason"] == ""


def test_exit_one_marks_blocked_with_the_first_line_of_the_message(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "b.md", "---\ntitle: B\nstatus: todo\n---\nbody\n")
    children = loop.watch_once({"r": str(repo)}, {}, 2, spawner([]))
    proc = children[str(path)][1]
    proc.returncode = 1
    proc.output = "blocked: gate: scope: evil.txt\nreport: C:/logs/loop-b.md\n"
    loop.watch_once({"r": str(repo)}, children, 2, spawner([]))
    task = taskfile.load_task(str(path))
    assert (task["status"], task["result"], task["pid"]) == ("blocked", "C:/logs/loop-b.md", "")
    assert task["reason"] == "gate: scope: evil.txt"


def test_stale_running_task_is_blocked_as_interrupted(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "s.md", "---\ntitle: S\nstatus: running\npid: 42\n---\nbody\n")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([str(repo)])
    task = taskfile.load_task(str(path))
    assert (task["status"], task["reason"], task["pid"]) == ("blocked", "interrupted", "")


def test_second_watcher_refuses_a_live_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(loop, "_pid_running", lambda pid: True)
    assert loop._take_lock() is True
    assert loop._take_lock() is False


def test_a_dead_lock_is_taken_over(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "watch.lock").write_text("999", encoding="utf-8")
    monkeypatch.setattr(loop, "LOGS", str(logs))
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    assert loop._take_lock() is True
    assert (logs / "watch.lock").read_text(encoding="utf-8") == str(os.getpid())


def test_child_gets_the_task_session_and_base(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "a.md", "---\ntitle: A\nstatus: todo\nfrom: session-7\nbase: dev\n---\nbody\n")
    started = []
    loop.watch_once({"r": str(repo)}, {}, 2, spawner(started))
    cmd, env = started[0]
    assert env["AGENTOPS_SESSION_ID"] == "session-7"
    assert cmd[cmd.index("--base") + 1] == "dev"


def test_an_answered_task_resumes_once(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "a.md", "---\ntitle: A\nstatus: todo\nresume: C:/logs/answer-x.md\n---\nbody\n")
    started = []
    loop.watch_once({"r": str(repo)}, {}, 2, spawner(started))
    cmd, _ = started[0]
    assert cmd[cmd.index("--resume") + 1:cmd.index("--resume") + 3] == ["--notes", "C:/logs/answer-x.md"]
    assert "resume:" not in path.read_text(encoding="utf-8")
