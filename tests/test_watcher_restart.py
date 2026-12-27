"""A task that outlives its watcher still ends as done or blocked (see loop._settle_orphan)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import dashboard  # noqa: E402
import loop  # noqa: E402
import taskfile  # noqa: E402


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


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "tasks").mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setattr(loop, "LOGS", str(logs))
    monkeypatch.setattr(config, "PATH", str(tmp_path / "no-user-settings.yaml"))
    return {"repo": repo, "tasks": repo / "tasks", "logs": logs}


def entry(env):
    return {"path": str(env["repo"]), "tasks": str(env["tasks"])}


def write(path, text, when):
    """A file with a known modification time, so a report's run can be told apart."""
    path.write_text(text, encoding="utf-8")
    os.utime(path, (when, when))
    return path


def running(env, name, when=1000, extra=""):
    return write(env["tasks"] / name, f"---\ntitle: {name}\nstatus: running\npid: 4242\n{extra}---\nbody\n", when)


def loop_report(env, slug, status, message, when, task_path):
    return write(env["logs"] / f"loop-{slug}-20261224-000000.md",
                 f"# loop: {slug}\n\n- status: **{status}**\n- message: {message}\n- task: `{task_path}`\n"
                 f"- branch: `factory/{slug}`\n", when)


def findings_report(env, slug, title, when):
    return write(env["logs"] / f"findings-{slug}-20261224-000000.md", f"# {title}\n\nthe answer\n", when)


def spawner(started):
    def spawn(cmd, env):
        started.append(cmd)
        return FakeProc(pid=1000 + len(started))
    return spawn


def tasks_named(started):
    return [Path(cmd[cmd.index("--task") + 1]).name for cmd in started]


def test_a_live_task_from_an_earlier_watcher_keeps_running(env, monkeypatch):
    task = running(env, "work.md")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: True)
    monkeypatch.setattr(loop, "_process_start", lambda pid: 999)      # before the task file was written
    started = []
    assert loop.watch_once({"r": entry(env)}, {}, 2, spawner(started)) == {}
    assert started == []                                   # not started a second time
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["pid"]) == ("running", "4242")


@pytest.mark.parametrize("report_status,message,want", [
    ("ready", "ready: done", "done"),
    ("blocked", "gate: scope: evil.txt", "blocked"),
])
def test_a_finished_coding_task_uses_this_runs_report(env, monkeypatch, report_status, message, want):
    task = running(env, "work.md", when=1000)
    report = loop_report(env, "work", report_status, message, when=1100, task_path=task)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["result"], loaded["pid"]) == (want, str(report), "")
    assert loaded["reason"] == ("" if want == "done" else message)


def test_without_a_report_from_this_run_the_task_is_interrupted(env, monkeypatch):
    task = running(env, "work.md", when=1000)
    old = loop_report(env, "work", "ready", "ready: an earlier run", when=900, task_path=task)
    taskfile.set_status(str(task), "running", pid=4242, result=str(old))
    os.utime(task, (1000, 1000))
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["reason"], loaded["result"], loaded["pid"]) == \
           ("blocked", "interrupted", "", "")            # the earlier run's report is not used


def test_an_interrupted_task_starts_again_once_after_a_restart(env, monkeypatch):
    task = running(env, "work.md")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    started = []
    loop._block_stale([entry(env)])                        # the first restart
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["pid"]) == ("todo", "")
    loop.watch_once({"r": entry(env)}, {}, 2, spawner(started))
    assert tasks_named(started) == ["work.md"] and "--retry" in started[0]      # goes on in its own worktree
    assert taskfile.load_task(str(task))["status"] == "running"

    loop._block_stale([entry(env)])                        # cut off again: now it waits for the user
    loop.watch_once({"r": entry(env)}, {}, 2, spawner(started))
    loaded = taskfile.load_task(str(task))
    assert loaded["status"] == "blocked" and loaded["reason"].startswith("interrupted again")
    assert len(started) == 1

    taskfile.set_status(str(task), "todo", reason=None)    # the user's own retry earns a new automatic one
    loop.watch_once({"r": entry(env)}, {}, 2, spawner(started))
    loop._block_stale([entry(env)])
    assert taskfile.load_task(str(task))["status"] == "todo"


def test_a_task_that_ends_normally_after_its_automatic_retry_keeps_no_trace_of_it(env, monkeypatch):
    task = running(env, "work.md")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([entry(env)])
    children = loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    proc = children[str(task)][1]
    proc.returncode, proc.output = 0, "ready: done\nreport: C:/logs/loop-work.md\n"
    loop.watch_once({"r": entry(env)}, children, 2, spawner([]))
    assert taskfile.load_task(str(task))["status"] == "done"
    assert "restarted" not in task.read_text(encoding="utf-8")


def test_an_interrupted_question_starts_again_too(env, monkeypatch):
    task = running(env, "why.md", extra="type: investigation\n")
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([entry(env)])
    assert taskfile.load_task(str(task))["status"] == "todo"


def test_a_task_number_another_program_got_after_a_restart_is_not_the_task(env, monkeypatch):
    task = running(env, "work.md", when=1000)
    taskfile.set_status(str(task), "running", pid=os.getpid())      # a live program, started long after the file's time
    os.utime(task, (1000, 1000))
    loop._block_stale([entry(env)])
    assert taskfile.load_task(str(task))["status"] == "todo"


def test_a_live_process_older_than_the_task_file_is_the_task(env):
    task = running(env, "work.md")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        taskfile.set_status(str(task), "running", pid=child.pid)      # as the watcher does right after the start
        loop._block_stale([entry(env)])
        assert taskfile.load_task(str(task))["status"] == "running"
    finally:
        child.kill()
        child.wait()


def test_process_start_is_the_real_time_and_unknown_for_no_process():
    before = time.time()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert before - 2 <= loop._process_start(child.pid) <= time.time() + 2
    finally:
        child.kill()
        child.wait()
    assert loop._process_start(0) is None


@pytest.mark.parametrize("report_status,message,want", [
    ("ready", "ready: done", "done"),
    ("blocked", "gate: scope: evil.txt", "blocked"),
])
def test_a_task_that_finished_while_no_watcher_ran_keeps_its_result(env, monkeypatch, report_status, message, want):
    task = running(env, "work.md", when=1000)
    report = loop_report(env, "work", report_status, message, when=1100, task_path=task)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop._block_stale([entry(env)])                        # what a new watcher does first
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["result"], loaded["pid"]) == (want, str(report), "")
    assert loaded["reason"] == ("" if want == "done" else message)


def test_a_diagnosis_cut_off_by_the_watchers_end_is_interrupted(env, monkeypatch):
    task = write(env["tasks"] / "work.md", "---\ntitle: work\nstatus: diagnosing\n---\nbody\n", 1000)
    loop_report(env, "work", "blocked", "verdict: FAIL", when=1100, task_path=task)
    loop._block_stale([entry(env)])
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["reason"]) == ("blocked", "interrupted")


def test_a_lock_whose_number_another_program_got_does_not_stop_the_watcher(env, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(env["logs"].parent))
    (env["logs"] / "watch.lock").write_text(str(os.getppid()), encoding="utf-8")      # running, but no watcher
    assert dashboard.watcher_running() is False
    assert loop._take_lock() is True
    assert dashboard.watcher_running() is True


def test_the_lock_lasts_exactly_as_long_as_the_watcher(env, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(env["logs"].parent))
    code = (f"import sys, time; sys.path.insert(0, {os.path.dirname(loop.__file__)!r}); import loop; "
            f"loop.LOGS = {str(env['logs'])!r}; print(loop._take_lock(), flush=True); time.sleep(60)")
    other = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "True"
        assert dashboard.watcher_running() is True and loop._take_lock() is False
    finally:
        other.kill()                                       # as in a crash: nothing gets to clean up
        other.wait()
        other.stdout.close()
    assert dashboard.watcher_running() is False and loop._take_lock() is True


def test_a_finished_question_uses_this_runs_findings_report(env, monkeypatch):
    task = running(env, "why.md", when=1000, extra="type: investigation\n")
    report = findings_report(env, "why", "why.md", when=1100)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["result"], loaded["pid"]) == ("done", str(report), "")


def test_a_same_named_loop_report_of_another_task_is_not_used(env, monkeypatch):
    task = running(env, "cleanup.md", when=1000)
    other = env["repo"] / "elsewhere" / "tasks" / "cleanup.md"
    other.parent.mkdir(parents=True)
    other.write_text("---\ntitle: Other\nstatus: running\npid: 7\n---\nbody\n", encoding="utf-8")
    loop_report(env, "cleanup", "ready", "ready: another repository's run", when=1100, task_path=other)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["reason"], loaded["result"]) == ("blocked", "interrupted", "")


def test_a_same_named_findings_report_of_another_task_is_not_used(env, monkeypatch):
    task = running(env, "why.md", when=1000, extra="type: investigation\n")
    findings_report(env, "why", "Another question", when=1100)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    loop.watch_once({"r": entry(env)}, {}, 2, spawner([]))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["reason"], loaded["result"]) == ("blocked", "interrupted", "")


def test_a_child_this_watcher_started_is_reaped_as_before(env, monkeypatch):
    task = write(env["tasks"] / "work.md", "---\ntitle: Work\nstatus: todo\n---\nbody\n", 1000)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)    # the adopt check must leave its own child alone
    started = []
    children = loop.watch_once({"r": entry(env)}, {}, 2, spawner(started))
    assert tasks_named(started) == ["work.md"]
    loop.watch_once({"r": entry(env)}, children, 2, spawner(started))
    assert taskfile.load_task(str(task))["status"] == "running"
    proc = children[str(task)][1]
    proc.returncode = 0
    proc.output = "ready: done\nreport: C:/logs/loop-work.md\n"
    loop.watch_once({"r": entry(env)}, children, 2, spawner(started))
    loaded = taskfile.load_task(str(task))
    assert (loaded["status"], loaded["result"]) == ("done", "C:/logs/loop-work.md")


def test_a_failed_child_of_this_watcher_is_still_diagnosed(env, monkeypatch):
    task = write(env["tasks"] / "work.md", "---\ntitle: Work\nstatus: todo\n---\nbody\n", 1000)
    monkeypatch.setattr(loop, "_pid_running", lambda pid: False)
    called = []
    monkeypatch.setattr(loop, "unblock_call", lambda *a: called.append(a) or json.dumps(
        {"decision": "give_up", "why": "x", "needs": "decide it"}))
    started = []
    children = loop.watch_once({"r": entry(env)}, {}, 2, spawner(started))
    proc = children[str(task)][1]
    proc.returncode = 1
    proc.output = "blocked: verdict: VERDICT: FAIL\nreport: C:/logs/loop-work.md\n"
    loop.watch_once({"r": entry(env)}, children, 2, spawner(started))
    for thread in list(loop._DIAGNOSES):
        thread.join(30)
    assert called
    loaded = taskfile.load_task(str(task))
    assert loaded["status"] == "blocked" and loaded["reason"].startswith("needs you: ")
