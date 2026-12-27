"""run_loop: fetch, worktree, worker, one review fix round, finish, verdict, report."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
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
REAL_FINISH = finish.finish                      # the env fixture replaces it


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


@pytest.mark.parametrize("answer", ["VERDICT: FAIL\nQUESTION: which one?", "looks good to me",
                                    "Summary\nVERDICT: PASS\nOr rather:\nVERDICT: FAIL"])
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


def test_resume_refuses_without_the_worktree_when_the_branch_exists(env):
    git(env["repo"], "branch", f"factory/{SLUG}")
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
    monkeypatch.setattr(loop.harness.shutil, "which", lambda name: name)      # Claude Code need not be installed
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


def entry(repo, tasks=None):
    return {"path": str(repo), "tasks": str(tasks or repo / "tasks")}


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
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    assert started == [] and children == {}


def test_after_waits_until_the_other_file_is_done(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nbody\n")
    put(repo, "b.md", "---\ntitle: B\nstatus: todo\nafter: a\n---\nbody\n")
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    assert started_tasks(started) == ["a.md"]
    assert taskfile.load_task(str(repo / "tasks" / "b.md"))["status"] == "todo"
    taskfile.set_status(str(repo / "tasks" / "a.md"), "done")
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    assert started_tasks(started) == ["a.md", "b.md"]


def test_missing_after_file_blocks_without_running(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "b.md", "---\ntitle: B\nstatus: todo\nafter: a\n---\nbody\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    assert started == []
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and "a" in task["reason"]


def test_max_running_is_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    for name in "abc":
        put(repo, f"{name}.md", f"---\ntitle: {name}\nstatus: todo\n---\nbody\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 1, spawner(started))
    assert started_tasks(started) == ["a.md"]


def test_files_are_found_in_each_repository_and_the_loop_gets_that_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    one, two = watch_repo(tmp_path), tmp_path / "second"
    subprocess.run(["git", "init", "-q", "-b", "main", str(two)], check=True)
    put(one, "one.md", "---\ntitle: One\nstatus: todo\n---\nbody\n")
    put(two, "two.md", "---\ntitle: Two\nstatus: todo\n---\nbody\n")
    started = []
    loop.watch_once({"one": entry(one), "two": entry(two)}, {}, 2, spawner(started))
    got = {(cmd[cmd.index("--repo") + 1], cmd[cmd.index("--task") + 1]) for cmd, _ in started}
    assert got == {(str(one), str(one / "tasks" / "one.md")), (str(two), str(two / "tasks" / "two.md"))}


def test_watcher_skips_a_path_that_is_not_a_git_repository(tmp_path, capsys):
    assert loop.watcher_repos({"repos": {"no": entry(tmp_path)}}) == {}
    assert "not a git repository" in capsys.readouterr().err


def test_watcher_keeps_an_entry_whose_tasks_folder_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    gone = tmp_path / "gone"
    repos = loop.watcher_repos({"repos": {"r": entry(repo, gone)}})
    assert repos == {"r": {"path": str(repo), "tasks": str(gone)}}      # kept, so files written later are seen
    assert "tasks folder not found" in capsys.readouterr().err
    gone.mkdir()
    (gone / "a.md").write_text("---\ntitle: A\nstatus: todo\n---\nbody\n", encoding="utf-8")
    started = []
    loop.watch_once(repos, {}, 2, spawner(started))
    assert started_tasks(started) == ["a.md"]


def test_a_tasks_folder_outside_the_repository_is_scanned_and_the_loop_gets_the_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    outside = tmp_path / "tasks" / "r"
    outside.mkdir(parents=True)
    task = outside / "a.md"
    task.write_text("---\ntitle: A\nstatus: todo\n---\nbody\n", encoding="utf-8")
    started = []
    loop.watch_once({"r": entry(repo, outside)}, {}, 2, spawner(started))
    assert [(cmd[cmd.index("--repo") + 1], cmd[cmd.index("--task") + 1]) for cmd, _ in started] == \
           [(str(repo), str(task))]


def test_a_file_in_the_repository_tasks_folder_is_not_started_when_another_tasks_folder_is_set(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nbody\n")
    outside = tmp_path / "tasks" / "r"
    outside.mkdir(parents=True)
    started = []
    loop.watch_once({"r": entry(repo, outside)}, {}, 2, spawner(started))
    assert started == []


def test_exit_zero_marks_done_and_records_the_report(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nbody\n")
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner([]))
    proc = children[str(path)][1]
    proc.returncode = 0
    proc.output = "ready: ok\nreport: C:/logs/loop-a.md\n"
    loop.watch_once({"r": entry(repo)}, children, 2, spawner([]))
    task = taskfile.load_task(str(path))
    assert (task["status"], task["result"], task["pid"]) == ("done", "C:/logs/loop-a.md", "")
    assert task["reason"] == ""


def test_exit_one_marks_blocked_with_the_first_line_of_the_message(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    limits(monkeypatch, unblock_attempts=0)
    repo = watch_repo(tmp_path)
    path = put(repo, "b.md", "---\ntitle: B\nstatus: todo\n---\nbody\n")
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner([]))
    proc = children[str(path)][1]
    proc.returncode = 1
    proc.output = "blocked: gate: scope: evil.txt\nreport: C:/logs/loop-b.md\n"
    loop.watch_once({"r": entry(repo)}, children, 2, spawner([]))
    task = taskfile.load_task(str(path))
    assert (task["status"], task["result"], task["pid"]) == ("blocked", "C:/logs/loop-b.md", "")
    assert task["reason"] == "gate: scope: evil.txt"


def test_stale_running_task_is_started_again_not_left_running(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "s.md", "---\ntitle: S\nstatus: running\npid: 42\n---\nbody\n")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([entry(repo)])
    task = taskfile.load_task(str(path))
    assert (task["status"], task["pid"]) == ("todo", "")


def test_second_watcher_refuses_a_live_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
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
    loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    cmd, env = started[0]
    assert env["AGENTOPS_SESSION_ID"] == "session-7"
    assert cmd[cmd.index("--base") + 1] == "dev"


def test_an_answered_task_resumes_once(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "a.md", "---\ntitle: A\nstatus: todo\nresume: C:/logs/answer-x.md\n---\nbody\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    cmd, _ = started[0]
    assert cmd[cmd.index("--resume") + 1:cmd.index("--resume") + 3] == ["--notes", "C:/logs/answer-x.md"]
    assert "resume:" not in path.read_text(encoding="utf-8")


def fails_then_passes(rec, *answers):
    left = list(answers)

    def verdict(worktree, task, model):
        rec["verdict"].append(worktree)
        return left.pop(0) if left else "VERDICT: PASS"
    return verdict


def limits(monkeypatch, **changes):
    real = config.load

    def load(*a):
        cfg = real(*a)
        cfg["limits"] = {**cfg["limits"], **changes.get("limits", {})}
        cfg.update({k: v for k, v in changes.items() if k != "limits"})
        return cfg
    monkeypatch.setattr(config, "load", load)


def test_a_failed_verdict_goes_back_to_the_worker(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    fails_then_passes(rec, "VERDICT: FAIL\nno test for the empty list"))
    assert status == "ready", message
    assert len(rec["worker"]) == 2 and len(rec["verdict"]) == 2
    assert "no test for the empty list" in Path(rec["worker"][1][3]).read_text(encoding="utf-8")
    assert "worker rounds: 2 (cheap, cheap)" in reports(env)[0].read_text(encoding="utf-8")


def test_later_fix_rounds_move_up_a_tier_and_stop_at_the_limit(env, monkeypatch):
    limits(monkeypatch, limits={"fix_rounds": 2}, escalate=True)
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: FAIL\nstill wrong"))
    assert status == "blocked" and message.startswith("verdict:")
    assert [w[2] for w in rec["worker"]] == ["cheap", "cheap", "strong"]
    limits(monkeypatch, escalate=False)
    assert loop._next_tier(config.load(), "cheap") == "cheap"


def test_a_question_for_the_user_is_not_sent_to_the_worker(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: FAIL\nQUESTION: should old links keep working?"))
    assert status == "blocked" and len(rec["worker"]) == 1


def test_a_sentence_before_the_verdict_does_not_stop_a_finished_task(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "I have read both files.\n\nVERDICT: PASS\nAll fine."))
    assert status == "ready", message


def test_a_small_decision_goes_to_the_worker_and_into_the_report(env):
    rec, seen = calls(), []
    answers = iter(["VERDICT: FAIL\nDECIDED: How long may a title be? -> 200 characters\nCut the title.", "VERDICT: PASS"])

    def verdict(worktree, task, model):
        seen.append(task["body"])
        return next(answers)

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"), verdict)
    assert status == "ready", message
    assert "200 characters" in Path(rec["worker"][1][3]).read_text(encoding="utf-8")
    assert "How long" not in seen[0] and "How long may a title be? -> 200 characters" in seen[1]      # it is not weighed again
    assert "## Decided for the user\n\n- DECIDED: How long may a title be? -> 200 characters\n" in reports(env)[0].read_text(encoding="utf-8")


def test_a_risky_decision_waits_for_the_user(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: FAIL\nDECIDED: What about old rows? -> delete them"))
    assert status == "blocked" and "QUESTION: What about old rows?" in message and len(rec["worker"]) == 1


def test_the_final_review_knows_what_the_user_answered(env):
    rec, seen = calls(), []
    loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                  verdict_text(rec, "VERDICT: FAIL\nQUESTION: Tabs or a sidebar?"))
    answer = Path(env["logs"]) / f"answer-{reports(env)[0].stem}.md"
    answer.write_text("# Why the task stopped\n\nQUESTION: Tabs or a sidebar?\n\n# The user's answer: follow it\n\nA sidebar.\n", encoding="utf-8")

    def verdict(worktree, task, model):
        seen.append(task["body"])
        return "VERDICT: PASS"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"), verdict,
                                    resume_notes=str(answer))
    assert status == "ready", message
    assert seen[0].startswith("Do the thing.") and "Tabs or a sidebar?" in seen[0] and seen[0].rstrip().endswith("A sidebar.")


def test_a_failed_check_goes_back_with_what_it_printed(env, monkeypatch):
    task = Path(env["task"])
    check = f'"{sys.executable}" -c "import os,sys;print(\'boom 42\');sys.exit(not os.path.exists(\'fixed.txt\'))"'
    task.write_text(TASK.replace("checks:", f"checks: {check}"), encoding="utf-8")
    rec = calls()

    def worker(folder, task_path, tier, notes):
        rec["worker"].append(notes)
        Path(folder, "fixed.txt" if notes else "worker.txt").write_text("x\n", encoding="utf-8")
        return True, "done"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker, review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert len(rec["worker"]) == 2 and "boom 42" in Path(rec["worker"][1]).read_text(encoding="utf-8")


def test_the_reviewer_sees_the_task_and_the_task_wins_over_a_finding(env):
    rec, seen = calls(), []

    def review(folder):
        seen.append(Path(folder, ".agentops", "goal.md").read_text(encoding="utf-8"))
        return "1. do more than the task says"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review, verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert loop.load_task(env["task"])["body"] in seen[0]
    notes = Path(rec["worker"][1][3]).read_text(encoding="utf-8")
    assert notes.startswith("1. do more") and "follow the task" in notes


def test_the_budget_can_stop_a_run(env, monkeypatch):
    limits(monkeypatch, limits={"stop_at_budget": True}, budget=1.0)
    monkeypatch.setattr(loop.usage, "spent_today", lambda: 1.25)
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked" and message.startswith("budget: $1.25 of $1.00") and rec["worker"] == []


def test_retry_goes_on_in_the_same_worktree_with_why_it_stopped(env, monkeypatch):
    limits(monkeypatch, limits={"fix_rounds": 0})
    rec = calls()
    run = lambda verdict: loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                        review_text(rec, "NO FINDINGS"), verdict, retry=True)
    assert run(verdict_text(rec, "VERDICT: FAIL\nthe total is off by one"))[0] == "blocked"      # nothing there yet: fresh
    assert rec["worker"][0][3] is None
    status, message = run(verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert "off by one" in Path(rec["worker"][1][3]).read_text(encoding="utf-8")


def test_retry_leaves_the_worktree_of_another_task_alone(env, tmp_path):
    rec = calls()
    args = ("cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert loop.run_loop(env["repo"], env["task"], *args)[0] == "ready"
    other = tmp_path / "other" / f"{SLUG}.md"
    other.parent.mkdir()
    other.write_text(TASK, encoding="utf-8")
    status, message = loop.run_loop(env["repo"], str(other), *args, retry=True)
    assert status == "blocked" and "belongs to" in message and len(rec["worker"]) == 1


def committed(env, name, file, text):
    """A finished earlier task: its file says done and its branch holds the change."""
    repo = env["repo"]
    git(repo, "checkout", "-q", "-b", f"factory/{name}", "origin/main")
    Path(repo, file).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", name)
    git(repo, "checkout", "-q", "main")
    (env["tmp"] / f"{name}.md").write_text(f"---\ntitle: {name}\nallowed: {file}\nstatus: done\n---\nx\n", encoding="utf-8")


def test_a_later_task_starts_with_the_earlier_tasks_changes(env, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(loop, "LOGS", str(env["logs"]))
    committed(env, "first", "one.txt", "1\n")
    Path(env["task"]).write_text(TASK.replace("tier:", "after: first\ntier:"), encoding="utf-8")
    rec, seen = calls(), []

    def worker(folder, *rest):
        seen.append(Path(folder, "one.txt").exists())
        return worker_ok(rec)(folder, *rest)

    def verdict(folder, task, model):
        seen.append(git(folder, "diff", "--name-only", loop.START + "...HEAD").stdout.split())
        return "VERDICT: PASS"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker, review_text(rec, "NO FINDINGS"), verdict)
    assert status == "ready", message
    assert seen == [True, ["worker.txt"]]               # the review looks at this task's own change only


def test_an_unfinished_earlier_task_blocks(env):
    (env["tmp"] / "first.md").write_text("---\ntitle: f\nstatus: blocked\n---\nx\n", encoding="utf-8")
    Path(env["task"]).write_text(TASK.replace("tier:", "after: first\ntier:"), encoding="utf-8")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert (status, message) == ("blocked", "after: first is blocked, not done")


def test_what_an_investigation_found_reaches_the_coding_task(env):
    found = env["tmp"] / "findings.md"
    found.write_text("the cache is never cleared", encoding="utf-8")
    (env["tmp"] / "why.md").write_text(f"---\ntitle: Why\ntype: investigation\nstatus: done\nresult: {found}\n---\nx\n",
                                       encoding="utf-8")
    Path(env["task"]).write_text(TASK.replace("tier:", "after: why\ntier:"), encoding="utf-8")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "NO FINDINGS"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert "never cleared" in (worktree(env) / ".agentops" / "context.md").read_text(encoding="utf-8")


JOIN = "---\ntitle: Put together\ntype: join\nafter: first, second\nallowed: *.txt\nchecks: {check}\ntier: cheap\n---\nAll of it.\n"


def join_env(env, monkeypatch, one, two, check="git --version"):
    monkeypatch.undo()                                  # the real finish: a join commits
    monkeypatch.setattr(loop, "LOGS", str(env["logs"]))
    committed(env, "first", *one)
    committed(env, "second", *two)
    Path(env["task"]).write_text(JOIN.format(check=check), encoding="utf-8")


def test_a_join_puts_the_branches_together_without_a_worker(env, monkeypatch):
    join_env(env, monkeypatch, ("one.txt", "1\n"), ("two.txt", "2\n"))
    rec, seen = calls(), []

    def verdict(folder, task, model):
        seen.extend(git(folder, "diff", "--name-only", loop.START + "...HEAD").stdout.split())
        return "VERDICT: PASS"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "x"), verdict)
    assert status == "ready", message
    assert rec["worker"] == [] and rec["review"] == [] and seen == ["one.txt", "two.txt"]


def test_a_join_has_a_worker_settle_a_conflict(env, monkeypatch):
    join_env(env, monkeypatch, ("same.txt", "from one\n"), ("same.txt", "from two\n"))
    rec = calls()

    def worker(folder, task_path, tier, notes):
        rec["worker"].append(Path(notes).read_text(encoding="utf-8"))
        Path(folder, "same.txt").write_text("from one\nfrom two\n", encoding="utf-8")
        return True, "done"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker, review_text(rec, "x"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert len(rec["worker"]) == 1 and "same.txt" in rec["worker"][0]
    assert git(worktree(env), "show", "HEAD:same.txt").stdout == "from one\nfrom two\n"


def test_a_join_makes_one_finished_change_fit_the_branch_as_it_is_now(env, monkeypatch):
    join_env(env, monkeypatch, ("same.txt", "from one\n"), ("two.txt", "2\n"))
    repo = env["repo"]
    Path(repo, "same.txt").write_text("mine meanwhile\n", encoding="utf-8")
    git(repo, "add", "same.txt"), git(repo, "commit", "-qm", "Mine")
    Path(env["task"]).write_text(JOIN.format(check="git --version").replace("first, second", "first"), encoding="utf-8")
    rec = calls()

    def worker(folder, task_path, tier, notes):
        Path(folder, "same.txt").write_text("mine meanwhile\nfrom one\n", encoding="utf-8")
        return True, "done"

    status, message = loop.run_loop(repo, env["task"], "cheap", "opus", worker, review_text(rec, "x"), verdict_text(rec, "VERDICT: PASS"), base="main")
    assert status == "ready", message
    merged = subprocess.run(["git", "-C", str(repo), "merge", "-q", "factory/" + loop._slug(env["task"])], capture_output=True, text=True)
    assert merged.returncode == 0 and Path(repo, "same.txt").read_text(encoding="utf-8") == "mine meanwhile\nfrom one\n"


def test_a_join_blocks_while_conflict_lines_are_left(env, monkeypatch):
    join_env(env, monkeypatch, ("same.txt", "from one\n"), ("same.txt", "from two\n"))
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", lambda *a: (True, "done"), review_text(rec, "x"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked" and "still in conflict: same.txt" in message


def test_a_join_stopped_in_a_conflict_goes_on_from_there(env, monkeypatch):
    join_env(env, monkeypatch, ("same.txt", "from one\n"), ("same.txt", "from two\n"))
    rec = calls()
    run = lambda **k: loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "x"),
                                    verdict_text(rec, "VERDICT: PASS"), **k)
    assert run()[0] == "blocked"
    worktree(env).joinpath("same.txt").write_text("settled by hand\n", encoding="utf-8")
    status, message = run(retry=True)
    assert status == "ready", message
    assert git(worktree(env), "show", "HEAD:same.txt").stdout == "settled by hand\n"


def test_a_join_leaves_a_deleted_file_to_the_user(env, monkeypatch):
    join_env(env, monkeypatch, ("one.txt", "1\n"), ("base.txt", "changed\n"))
    repo = env["repo"]
    git(repo, "checkout", "-q", "factory/first")
    git(repo, "rm", "-q", "base.txt")
    git(repo, "commit", "-qm", "drop it")
    git(repo, "checkout", "-q", "main")
    Path(env["task"]).write_text(JOIN.format(check="git --version").replace("*.txt", "*"), encoding="utf-8")
    rec = calls()
    run = lambda **k: loop.run_loop(repo, env["task"], "cheap", "opus", worker_ok(rec), review_text(rec, "x"),
                                    verdict_text(rec, "VERDICT: PASS"), **k)
    status, message = run()
    assert status == "blocked" and "deleted" in message and "base.txt" in message and rec["worker"] == []
    assert run(retry=True)[0] == "blocked"                    # still not decided
    git(worktree(env), "rm", "-q", "base.txt")
    status, message = run(retry=True)
    assert status == "ready", message


def test_a_retry_after_a_failed_verdict_call_only_repeats_the_review(env, monkeypatch):
    monkeypatch.undo()                                  # the real finish: it commits
    monkeypatch.setattr(loop, "LOGS", str(env["logs"]))
    rec = calls()

    def limit(folder, task, model):
        raise RuntimeError("usage limit reached")
    run = lambda verdict, **k: loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                             review_text(rec, "NO FINDINGS"), verdict, **k)
    status, message = run(limit)
    assert (status, message) == ("blocked", "verdict: usage limit reached")
    status, message = run(verdict_text(rec, "VERDICT: PASS"), retry=True)
    assert status == "ready", message
    assert len(rec["worker"]) == 1 and len(rec["review"]) == 1
    assert git(worktree(env), "rev-parse", "HEAD").stdout.strip() in message


def test_a_join_sends_a_failed_check_to_a_worker(env, monkeypatch):
    check = f'"{sys.executable}" -c "import os,sys;sys.exit(not os.path.exists(\'glue.txt\'))"'
    join_env(env, monkeypatch, ("one.txt", "1\n"), ("two.txt", "2\n"), check)
    rec = calls()

    def worker(folder, task_path, tier, notes):
        rec["worker"].append(notes)
        Path(folder, "glue.txt").write_text("x\n", encoding="utf-8")
        return True, "done"

    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker, review_text(rec, "x"),
                                    verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    assert len(rec["worker"]) == 1 and "glue.txt" in git(worktree(env), "show", "--name-only", "HEAD").stdout


def test_tasks_that_change_the_same_files_do_not_run_together(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    put(repo, "a.md", "---\ntitle: A\nallowed: src/*\nstatus: todo\n---\nx\n")
    b = put(repo, "b.md", "---\ntitle: B\nallowed: src/app.py\nstatus: todo\n---\nx\n")
    put(repo, "c.md", "---\ntitle: C\nallowed: docs/*\nstatus: todo\n---\nx\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_tasks(started) == ["a.md", "c.md"]
    head = loop.load_task(str(b))
    assert head["status"] == "todo" and '"A" is running' in head["reason"]


def test_questions_run_beside_coding_tasks_with_a_limit_of_their_own(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    for name in "abc":
        put(repo, f"{name}.md", "---\ntitle: Q\ntype: investigation\nstatus: todo\n---\nwhy?\n")
    put(repo, "d.md", "---\ntitle: D\nallowed: x\nstatus: todo\n---\nx\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 1, spawner(started), max_reading=2)
    assert started_tasks(started) == ["a.md", "b.md", "d.md"]
    assert [Path(cmd[1]).name for cmd, _ in started] == ["ask.py", "ask.py", "loop.py"]


def test_the_watcher_starts_nothing_over_a_budget_that_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    limits(monkeypatch, limits={"stop_at_budget": True}, budget=1.0)
    monkeypatch.setattr(loop.usage, "spent_today", lambda: 2.0)
    repo = watch_repo(tmp_path)
    path = put(repo, "a.md", "---\ntitle: A\nstatus: todo\n---\nx\n")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    assert started == [] and "waiting: budget" in loop.load_task(str(path))["reason"]


def test_without_resume_an_existing_worktree_is_still_refused(env):
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "ready", message
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", "opus", worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked" and "already exists" in message
    assert rec["worker"] == []
    assert worktree(env).exists()


def unblock_env(tmp_path, monkeypatch, task_text=None):
    repo = watch_repo(tmp_path)
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setattr(loop, "LOGS", str(logs))
    path = put(repo, "work.md", task_text or "---\ntitle: W\nstatus: todo\n---\nbody\n")
    report = logs / "loop-work-20261224-000000.md"
    report.write_text("# loop: work\n", encoding="utf-8")
    return repo, logs, path, report


def fail_child(children, path, report, reason="verdict: VERDICT: FAIL"):
    proc = children[str(path)][1]
    proc.returncode = 1
    proc.output = f"blocked: {reason}\nreport: {report}\n"


def settle():
    """Wait for the background diagnoses the watcher started (it must not block on them itself)."""
    for thread in list(loop._DIAGNOSES):
        thread.join(30)
    assert not [t for t in loop._DIAGNOSES if t.is_alive()], "a diagnosis did not finish"


def test_verdict_block_is_diagnosed_and_retried_with_notes(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    seen = []

    def fake_call(worktree, model, prompt):
        seen.append((worktree, model, prompt))
        return json.dumps({"decision": "retry", "why": "missed test",
                           "notes": "## In plain words\n- add the missing test"})

    monkeypatch.setattr(loop, "unblock_call", fake_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    assert started_tasks(started) == ["work.md"]
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    assert len(seen) == 1
    assert seen[0][0].endswith("factory-work") and seen[0][1] == "claude-code:sonnet"
    assert "verdict: VERDICT: FAIL" in seen[0][2]
    task = taskfile.load_task(str(path))
    assert task["status"] == "running" and task["reason"] == ""
    assert loop._header(str(path))["attempts"] == "1"
    retry_cmd = started[-1][0]
    assert retry_cmd[retry_cmd.index("--resume") + 1:retry_cmd.index("--resume") + 3][0] == "--notes"
    notes_path = retry_cmd[retry_cmd.index("--notes") + 1]
    assert Path(notes_path).read_text(encoding="utf-8") == "## In plain words\n- add the missing test"
    assert str(path) in children
    log = logs / "unblock-work-1.md"
    text = log.read_text(encoding="utf-8")
    assert "## Sources" in text and "## Answer" in text and "block reason" in text


def test_unblock_stops_after_the_configured_attempts(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    called = []

    def fake_call(worktree, model, prompt):
        called.append(model)
        return json.dumps({"decision": "retry", "why": "x", "notes": "## In plain words\n- try again"})

    monkeypatch.setattr(loop, "unblock_call", fake_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    for n in (1, 2):
        fail_child(children, path, report)
        loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
        settle()
        assert loop._header(str(path))["attempts"] == str(n)
        assert taskfile.load_task(str(path))["status"] == "running"
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and task["reason"].startswith("needs you: ")
    assert "used up" in task["reason"]
    assert loop._header(str(path))["attempts"] == "2"
    assert called == ["claude-code:sonnet"] * 2
    assert len(started) == 3                           # first run + two retries, no third
    assert str(path) not in children
    assert "QUESTION:" not in report.read_text(encoding="utf-8")       # it stopped, but there is nothing to answer


def test_a_question_for_the_user_is_not_answered_by_the_diagnosis(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    monkeypatch.setattr(loop, "unblock_call", lambda *a: pytest.fail("the user has to decide this"))
    report.write_text(report.read_text(encoding="utf-8") + "\n## Verdict\n\nVERDICT: FAIL\nQUESTION: Delete the old rows?\n", encoding="utf-8")
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner([]))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner([]))
    settle()
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and task["result"] == str(report)


def test_unblock_give_up_leaves_needs_you_and_a_question(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    def call(*a):
        loop.usage.record("unblock", "sonnet", "claude-code", input=1)
        return json.dumps({"decision": "give_up", "why": "needs a design choice", "needs": "decide the layout"})
    monkeypatch.setattr(loop, "unblock_call", call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked"
    assert task["reason"] == "needs you: decide the layout"
    assert task["result"] == str(logs / "unblock-work-1.md")
    assert loop._header(str(path))["attempts"] == "1"
    assert "QUESTION: decide the layout" in report.read_text(encoding="utf-8")
    assert [r["task"] for r in loop.usage.read()] == [str(path)]        # its price counts towards the task
    assert len(started) == 1
    assert (logs / "unblock-work-1.md").exists()


def test_unblock_answer_that_is_not_json_is_a_give_up(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    monkeypatch.setattr(loop, "unblock_call", lambda *a: "I think the worker should try again")
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked"
    assert task["reason"].startswith("needs you: ")
    assert task["result"] == str(logs / "unblock-work-1.md")
    assert "QUESTION: " not in report.read_text(encoding="utf-8")
    assert len(started) == 1


def test_interrupted_task_gets_no_diagnosis(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "s.md", "---\ntitle: S\nstatus: running\npid: 42\n---\nbody\n")
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a))
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([entry(repo)])
    assert taskfile.load_task(str(path))["status"] == "todo"
    taskfile.set_status(str(path), "running", pid=42)
    loop._block_stale([entry(repo)])
    assert taskfile.load_task(str(path))["status"] == "blocked"
    assert called == []


def test_stopped_task_gets_no_diagnosis(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    repo = watch_repo(tmp_path)
    path = put(repo, "s.md", "---\ntitle: S\nstatus: blocked\nreason: stopped\nstep: verdict\n---\nbody\n")
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a))
    loop.watch_once({"r": entry(repo)}, {}, 2, spawner([]))
    task = taskfile.load_task(str(path))
    assert (task["status"], task["reason"]) == ("blocked", "stopped")
    assert called == []


def test_unknown_repo_gets_no_diagnosis(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a))
    not_a_repo = tmp_path / "nowhere"
    (not_a_repo / "tasks").mkdir(parents=True)
    path = not_a_repo / "tasks" / "x.md"
    path.write_text("---\ntitle: X\nstatus: todo\n---\nbody\n", encoding="utf-8")
    repos = loop.watcher_repos({"repos": {"gone": entry(not_a_repo)}})
    assert repos == {}
    assert loop.watch_once(repos, {}, 2, spawner([])) == {}
    assert called == []
    assert "status: todo" in path.read_text(encoding="utf-8")


def test_fetch_block_gets_no_diagnosis(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a))
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report, reason="fetch: could not read from remote")
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and task["reason"].startswith("fetch:")
    header = loop._header(str(path))
    assert header["step"] == "fetch" and not header.get("attempts")
    assert called == [] and len(started) == 1
    assert not list(logs.glob("unblock-*.md"))


def test_unblock_attempts_zero_makes_no_call(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=0)
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a))
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    task = taskfile.load_task(str(path))
    assert task["status"] == "blocked" and task["reason"].startswith("verdict:")
    assert called == [] and len(started) == 1
    assert not list(logs.glob("unblock-*.md"))


@pytest.mark.parametrize("config_text,expected", [
    (None, "claude-code:sonnet"),
    ("roles:\n  final:\n    harness: opencode\n    models: [github-copilot/gpt-6.2-sol]\n",
     "github-copilot/gpt-6.2-sol"),
    ("unblock_model: haiku\n", "claude-code:haiku"),
])
def test_diagnosis_model_follows_settings(tmp_path, monkeypatch, config_text, expected):
    config_path = tmp_path / "missing.yaml" if config_text is None else tmp_path / "config.yaml"
    if config_text is not None:
        config_path.write_text(config_text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(config_path))
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    captured = []

    def fake_call(worktree, model, prompt):
        captured.append(model)
        return json.dumps({"decision": "give_up", "why": "x", "needs": "y"})

    monkeypatch.setattr(loop, "unblock_call", fake_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    assert captured == [expected]


def test_unblock_call_uses_the_final_harness_read_only(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, "ok", "")

    monkeypatch.setattr(loop.shutil, "which", lambda name: name)
    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    monkeypatch.setattr(config, "PATH", str(tmp_path / "missing.yaml"))
    assert loop.unblock_call(str(tmp_path), "claude-code:sonnet", "prompt") == "ok"
    cmd, kw = seen[0]
    assert cmd[cmd.index("--model") + 1] == "sonnet" and "Read,Grep,Glob" in cmd
    assert kw["input"] == "prompt" and kw["cwd"] == str(tmp_path)

    config_path = tmp_path / "config.yaml"
    config_path.write_text("roles:\n  final:\n    harness: opencode\n    models: [github-copilot/gpt-6.2-sol]\n",
                           encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(config_path))
    opencode = []
    monkeypatch.setattr(loop, "opencode_verdict",
                        lambda wt, model, prompt, log=None: opencode.append((wt, model, prompt)) or "answer")
    assert loop.unblock_call(str(tmp_path), "github-copilot/gpt-6.2-sol", "prompt") == "answer"
    assert opencode == [(str(tmp_path), "github-copilot/gpt-6.2-sol", "prompt")]


def test_diagnosis_prompt_caps_the_diff_at_40000_characters(tmp_path, monkeypatch):
    repo = local_repo(tmp_path)
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setattr(loop, "LOGS", str(logs))
    monkeypatch.setattr(config, "PATH", str(tmp_path / "missing.yaml"))
    task = put(repo, "big.md", "---\ntitle: Big\nallowed: *\nchecks:\nstatus: todo\n---\nbody\n")
    worktrees = repo / ".claude" / "worktrees"
    worktrees.mkdir(parents=True)
    wt = worktrees / "factory-big"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "factory/big", "--no-track", "main")
    (wt / "base.txt").write_text("START\n" + "x" * 60_000 + "\nMIDDLE\n" + "y" * 20_000 + "\nEND\n",
                                 encoding="utf-8")
    report = logs / "loop-big-20261224-000000.md"
    report.write_text("# loop: big\n", encoding="utf-8")
    prompts = []

    def fake_call(worktree_path, model, prompt):
        prompts.append(prompt)
        return json.dumps({"decision": "give_up", "why": "x", "needs": "y"})

    monkeypatch.setattr(loop, "unblock_call", fake_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, task, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    settle()
    assert len(prompts) == 1
    assert "START" in prompts[0] and "END" not in prompts[0]
    assert "cut at 40,000 characters" in prompts[0]
    assert len(prompts[0]) < 60_000

def test_diagnosis_diff_shows_new_and_staged_files(tmp_path):
    repo = local_repo(tmp_path)
    worktrees = repo / ".claude" / "worktrees"
    worktrees.mkdir(parents=True)
    wt = worktrees / "factory-new"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "factory/new", "--no-track", "main")
    (wt / "brand-new.py").write_text("print('hello new file')\n", encoding="utf-8")
    (wt / "staged.txt").write_text("staged body\n", encoding="utf-8")
    git(wt, "add", "staged.txt")
    diff = loop._unblock_diff(str(wt), "main")
    assert "git status" in diff and "brand-new.py" in diff
    assert "hello new file" in diff               # the new file's text, which plain git diff omits
    assert "staged body" in diff                  # staged changes, which plain git diff omits too


def test_a_slow_diagnosis_does_not_stop_the_watcher(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    release = threading.Event()

    def slow_call(*args):
        release.wait(10)
        return json.dumps({"decision": "give_up", "why": "x", "needs": "y"})

    monkeypatch.setattr(loop, "unblock_call", slow_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    put(repo, "next.md", "---\ntitle: Next\nstatus: todo\n---\nbody\n")
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    assert started_tasks(started) == ["work.md", "next.md"]   # the scan did not wait for the model
    release.set()
    settle()


def test_an_answer_during_the_diagnosis_is_kept(tmp_path, monkeypatch):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    limits(monkeypatch, unblock_attempts=2)
    reached, release = threading.Event(), threading.Event()

    def waiting_call(*args):
        reached.set()
        release.wait(10)
        return json.dumps({"decision": "retry", "why": "x", "notes": "## In plain words\n- try again"})

    monkeypatch.setattr(loop, "unblock_call", waiting_call)
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner(started))
    fail_child(children, path, report)
    loop.watch_once({"r": entry(repo)}, children, 2, spawner(started))
    assert reached.wait(10)
    assert taskfile.load_task(str(path))["status"] == "diagnosing"   # not blocked-for-the-user yet
    taskfile.set_status(str(path), "todo", resume="C:/logs/answer-report.md", reason=None)
    release.set()
    settle()
    task = taskfile.load_task(str(path))
    assert (task["status"], task["resume"], task["reason"]) == ("todo", "C:/logs/answer-report.md", "")
    assert loop._header(str(path))["attempts"] == "1"
    assert len(started) == 1 and str(path) not in children   # the user's answer starts the retry, not us


def test_the_last_report_keeps_its_own_status_when_it_quotes_the_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path))
    loop._report("t", "blocked", "worker: # T\n\n- status: **FAIL: gate**\n- task: `old.md` (revision round)\n", "b",
                 "wt", "- status: **odd**", "", "repo", "new.md")
    fields = loop._last_report("t")[1]
    assert fields == {"status": "blocked", "worktree": "wt", "repo": "repo", "task": "new.md"}


def test_the_watcher_follows_the_settings_while_it_runs(tmp_path, monkeypatch, capsys):
    one, two, plain = tmp_path / "one", tmp_path / "two", tmp_path / "plain"
    for folder in (one, two, plain):
        folder.mkdir()
    for folder in (one, two):
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
    now = {"repos": {"one": {"path": str(one), "tasks": str(one / "tasks")}, "plain": {"path": str(plain), "tasks": str(plain / "tasks")}}, "warnings": []}
    monkeypatch.setattr(loop.config, "load", lambda *a, **k: now)
    fresh = []
    monkeypatch.setattr(loop, "_block_stale", lambda entries: fresh.append([os.path.basename(e["path"]) for e in entries]))
    said = set()
    first = loop.follow_settings(None, said)
    assert list(first) == ["one"] and fresh == [["one"]]
    now["repos"]["two"] = {"path": str(two), "tasks": str(two / "tasks")}
    second = loop.follow_settings(first, said)
    assert list(second) == ["one", "two"] and fresh[1:] == [["two"]]
    assert capsys.readouterr().err.count("not a git repository") == 1               # said once, not at every scan

    def broken(*a, **k):
        raise ValueError("line 3 is wrong")
    monkeypatch.setattr(loop.config, "load", broken)
    assert loop.follow_settings(second, said) == second                              # a mistake does not stop the watching
    assert loop.follow_settings(second, said) == second
    assert capsys.readouterr().err.count("line 3 is wrong") == 1
    with pytest.raises(ValueError):
        loop.follow_settings(None, set())                                            # at the start it still says so and stops


@pytest.mark.parametrize("tier, final", [("b-gone", None), ("review", None), (None, "openrouter/z-ai/glm-5.4")])
def test_a_model_the_settings_leave_out_stops_the_task_before_anything_starts(env, monkeypatch, tier, final):
    path = env["tmp"] / "only.yaml"
    path.write_text("providers: [github-copilot]\nroles:\n" + "".join(
        f"  {r}: {{harness: opencode, models: [github-copilot/m]}}\n" for r in ("coder", "reviewer", "final")), encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], tier, final, worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked" and message.startswith("task: ") and (tier or "allows only") in message
    assert rec == calls() and not worktree(env).exists()


def test_a_finish_command_out_of_bounds_waits_for_the_user_without_another_worker(env, monkeypatch):
    monkeypatch.setattr(finish, "finish", REAL_FINISH)
    Path(env["task"]).write_text(TASK.replace("allowed: *", "allowed: worker.txt").replace(
        "tier:", "finish: python -c \"open('built.txt', 'w').close()\"\ntier:"), encoding="utf-8")
    rec = calls()
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", None, worker_ok(rec),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"))
    assert status == "blocked" and "built.txt" in message and "allowed" in message
    assert message.split(":")[0] not in loop.UNBLOCK_STEPS and len(rec["worker"]) == 1 and rec["verdict"] == []


@pytest.mark.parametrize("status", ["cancelled", "todo"])        # stopped, or stopped and asked for again right away
def test_a_task_the_user_stopped_is_not_diagnosed_or_retried(tmp_path, monkeypatch, status):
    repo, logs, path, report = unblock_env(tmp_path, monkeypatch)
    monkeypatch.setattr(loop, "unblock_call", lambda *a: pytest.fail("a paid diagnosis"))
    children = loop.watch_once({"r": entry(repo)}, {}, 2, spawner([]))
    taskfile.set_status(str(path), status, reason="you stopped it", pid=None)
    children[str(path)][1].returncode = 1
    children[str(path)][1].output = "blocked: worker: failed\n"
    loop._reap(children, spawner([]))
    settle()
    task = taskfile.load_task(str(path))
    assert (task["status"], task["reason"], children) == (status, "you stopped it", {})


def test_a_run_records_the_task_and_the_loop_it_belongs_to(monkeypatch, tmp_path):
    monkeypatch.setenv(loop.usage.TASK, "C:/tasks/a.md")
    monkeypatch.setenv(loop.usage.LOOP, "42")
    assert loop.usage.owner() == {"owner": "C:/tasks/a.md", "loop": 42}
    monkeypatch.delenv(loop.usage.TASK)
    monkeypatch.setenv(loop.usage.LOOP, "")
    assert loop.usage.owner() == {}


SECRET = "sk-" + "a1" * 15


def test_no_report_or_note_repeats_a_secret_a_model_wrote(env, monkeypatch):
    rec, published = calls(), []
    monkeypatch.setattr(loop, "publish", lambda worktree, task, text: published.append(text) or "")
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", None, worker_ok(rec),
                                    review_text(rec, f"1. app.py:3 holds {SECRET}"), verdict_text(rec, f"VERDICT: PASS\n{SECRET}"))
    assert status == "ready" and len(rec["worker"]) == 2 and SECRET not in published[0]
    status, message = loop.run_loop(env["repo"], env["task"], "cheap", None, lambda *a: (False, f"it printed {SECRET}"),
                                    review_text(rec, "NO FINDINGS"), verdict_text(rec, "VERDICT: PASS"), retry=True)
    assert status == "blocked" and SECRET not in message and "looks like an API key" in message
    written = [p for p in env["logs"].glob("*.md")]
    assert len(written) >= 4 and not [p.name for p in written if SECRET in p.read_text(encoding="utf-8")]


def test_the_diagnosis_is_not_sent_secrets(tmp_path):
    repo = local_repo(tmp_path)
    (Path(repo) / "app.py").write_text(f"key = '{SECRET}'\n", encoding="utf-8")
    (Path(repo) / ".env").write_text("DB=postgres://me:hunter2@db\n", encoding="utf-8")
    prompt, _ = loop._unblock_prompt("t.md", f"task {SECRET}", "why", "", "", "", "", "", "", loop._unblock_diff(str(repo), "main"), "main")
    assert SECRET not in prompt and "hunter2" not in prompt and "app.py" in prompt and ".env" in prompt


def test_run_logs_are_cleaned_as_they_are_written(tmp_path, monkeypatch):
    (tmp_path / ".agentops").mkdir()
    line = json.dumps({"type": "text", "part": {"type": "text", "text": f"found {SECRET}"}})
    monkeypatch.setattr(loop.shutil, "which", lambda name: name)
    monkeypatch.setattr(loop.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, line + "\n", ""))
    loop.opencode_verdict(str(tmp_path), "m/x", "q", str(tmp_path / "log.jsonl"))
    text = (tmp_path / "log.jsonl").read_text(encoding="utf-8")
    assert SECRET not in text and json.loads(text)["part"]["text"] == "found [removed: looks like an API key]"


def commit(root, name, text="x\n"):
    (Path(root) / name).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", f"add {name}")


def run_clean(env, **more):
    rec = calls()
    return loop.run_loop(env["repo"], env["task"], "cheap", None, worker_ok(rec), review_text(rec, "NO FINDINGS"),
                         verdict_text(rec, "VERDICT: PASS"), **more)


def test_a_task_starts_from_what_was_merged_here_and_not_pushed_yet(env):
    commit(env["repo"], "merged_here.txt")
    git(env["repo"], "checkout", "-q", "-b", "something-else")                 # what is checked out does not matter
    status, message = run_clean(env)
    assert status == "ready", message
    assert (worktree(env) / "merged_here.txt").exists() and loop.START == "main"
    task = taskfile.load_task(env["task"])
    assert loop._unblock_base(env["repo"], task) == "main"


def test_when_both_sides_moved_on_it_starts_from_origin_and_says_what_is_missing(env):
    commit(env["repo"], "only_here.txt")
    commit(env["seed"], "only_there.txt")
    git(env["seed"], "push", "-q", "origin", "main")
    status, message = run_clean(env)
    assert status == "ready" and "1 commit that is only in your main is not in it" in message
    assert (worktree(env) / "only_there.txt").exists() and not (worktree(env) / "only_here.txt").exists()


def test_going_on_later_compares_with_where_the_task_started(env):
    commit(env["repo"], "merged_here.txt")
    run_clean(env)
    commit(env["seed"], "only_there.txt")                                      # since then the two went apart
    git(env["seed"], "push", "-q", "origin", "main")
    status, message = run_clean(env, retry=True)
    assert status == "ready" and loop.START == "main"
