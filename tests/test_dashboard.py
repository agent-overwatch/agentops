"""The dashboard reads two log formats it doesn't control; these fail when the parsing drifts."""
import gzip
import http.client
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import hosts  # noqa: E402
from adapters import claude_code, common  # noqa: E402


def write(path, *entries):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(e) + "\n" for e in entries))


def assistant(stop, *content, mid="m1"):
    return {"type": "assistant", "timestamp": "2026-01-01T00:00:00Z",
            "message": {"id": mid, "model": "claude-x", "stop_reason": stop, "usage": {"output_tokens": 10},
                        "content": list(content)}}


def tool(name, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


def text(t):
    return {"type": "text", "text": t}


def test_worker_log(tmp_path):
    log = str(tmp_path / "task-20260101-000000.jsonl")
    write(log, {"type": "agentops_start", "model": "openrouter/a/m1", "at": "2026-01-01T00:00:00",
                "title": "T", "worktree": "C:/w/one", "session": "s1", "skills": ["ponytail"]},
          {"type": "agentops_end", "status": "stalled"},
          {"type": "agentops_start", "model": "openrouter/a/m2", "at": "2026-01-01T00:01:00"},
          {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"input": {"filePath": "a/b/c.py"}}}},
          {"type": "step_finish", "part": {"type": "step-finish", "cost": 0.5}},
          {"type": "agentops_end", "status": "done", "seconds": 7},
          {"type": "agentops_gate", "ok": True})
    with open(log, "a", encoding="utf-8") as f:
        f.write('{"type": "half a li')
    run = dashboard.parse(log)
    assert [(m["name"], m["status"]) for m in run["models"]] == [("m1", "stalled"), ("m2", "done")]
    assert (run["cost"], run["tools"], run["events"], run["session"]) == (0.5, 1, ["read b/c.py"], "s1")
    assert run["skills"] == ["ponytail"] and dashboard.stage(run, 0) == "passed"


def test_transcript_is_read_incrementally(tmp_path):
    path = str(tmp_path / "s.jsonl")
    write(path, {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": "do it"}},
          assistant("tool_use", tool("Skill", skill="wow-addon")),
          assistant("tool_use", tool("Bash", command="ls")))
    t = claude_code.tail(path)
    assert (t["asked"], t["tools"], t["skills"], sum(t["out"].values())) == ("do it", 2, ["wow-addon"], 10)
    write(path, assistant("end_turn", text("Done.\nShould I merge it?"), mid="m2"))
    t = claude_code.tail(path)
    assert t["tools"] == 2 and sum(t["out"].values()) == 20
    assert dashboard.your_move(t, False, 10, 0) == (True, "Answer: Should I merge it?")


def test_your_move_states():
    base = {"tool": "", "say": "All done.", "stop": "end_turn"}
    assert dashboard.your_move(base, False, 10, 2)[1].startswith("Nothing yet. 2")
    asking = dict(base, stop="tool_use", tool="AskUserQuestion")
    assert dashboard.your_move(asking, False, 10, 0)[0] is True
    stuck = dict(base, stop="tool_use", tool="Bash")
    assert dashboard.your_move(stuck, False, 100, 0)[0] is True
    assert dashboard.your_move(stuck, False, 4000, 0)[0] is False


def test_alerts_only_once_and_only_for_questions():
    def task(you, urgent=True):
        return [{"id": "s", "title": "T", "urgent": urgent, "you": you}]
    seen = {}
    assert dashboard.new_alerts(task("Answer: ok?"), seen) == [("T", "Answer: ok?")]
    assert dashboard.new_alerts(task("Answer: ok?"), seen) == []
    assert dashboard.new_alerts(task("Nothing", False), seen) == []
    assert dashboard.new_alerts(task("Answer: ok?"), seen) == [("T", "Answer: ok?")]
    assert dashboard.new_alerts(task("Check the Claude app: ..."), {}) == []


def test_handovers(tmp_path):
    def run(start, **more):
        return dict({"worktree": str(tmp_path / "wt"), "title": "code", "revision": False, "gate": False,
                     "seconds": 10, "start": start, "models": [{"name": "m1", "status": "done"}]}, **more)
    stalled = [{"name": "m1", "status": "stalled"}, {"name": "m2", "status": "done"}]
    runs = [run(100, models=stalled), run(200, title="intermediate review", gate=None), run(300, revision=True)]
    edits = [(50, str(tmp_path / "wt" / "a.py")), (400, str(tmp_path / "wt" / "a.py")),
             (400, str(tmp_path / "wt-other" / "a.py"))]
    got = [(h["what"], h["why"]) for h in reversed(dashboard.handovers(runs, edits))]
    assert got == [("m1 \u2192 m2", "first model stalled"), ("checks failed", "the task's checks did not pass"),
                   ("sent back to the coder", "review notes, round 2"),
                   ("should go to Claude", "still failing after 2 rounds"), ("Claude took over", "after failed checks")]


def start_event(tmp_path, **more):
    return dict({"type": "agentops_start", "model": "m", "at": "2026-01-01T00:00:00", "title": "code",
                 "worktree": str(tmp_path), "tier": "cheap", "task": str(tmp_path / "t.md")}, **more)


def test_stop_kills_only_a_real_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    fake = tmp_path / "run_worker.py"
    fake.write_text("import time\ntime.sleep(60)\n")
    worker = subprocess.Popen([sys.executable, str(fake)])
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        for name, pid in (("real", worker.pid), ("reused", other.pid)):
            write(str(tmp_path / "logs" / f"{name}.jsonl"), start_event(tmp_path, pid=pid))
        assert dashboard.act("stop", "reused") == (False, "its process is already gone")
        assert other.poll() is None
        assert dashboard.act("stop", "real") == (True, "stopped")
        worker.wait(timeout=15)
        assert dashboard.stage(dashboard.parse(str(tmp_path / "logs" / "real.jsonl")), 0) == "stopped"
        assert dashboard.act("stop", "real")[0] is False and dashboard.act("stop", "../real")[0] is False
    finally:
        worker.kill()
        other.kill()


@pytest.fixture
def running(tmp_path, monkeypatch):
    """A watched task whose loop.py has a worker of its own running, both real processes that only sleep."""
    repo = task_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    path = repo / "tasks" / "a.md"
    path.parent.mkdir(exist_ok=True)
    (tmp_path / "run_worker.py").write_text("import time\ntime.sleep(60)\n")
    (tmp_path / "loop.py").write_text(
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, sys.argv[1]])\nprint(p.pid, flush=True)\np.wait()\n"
        "open(sys.argv[1] + '.next', 'w').close()\ntime.sleep(60)\n")         # what a retry on another model would be
    loops = subprocess.Popen([sys.executable, str(tmp_path / "loop.py"), str(tmp_path / "run_worker.py"), "--task", str(path)],
                             stdout=subprocess.PIPE, text=True)
    worker = int(loops.stdout.readline())
    path.write_text(f"---\ntitle: a\nstatus: running\npid: {loops.pid}\n---\nx\n", encoding="utf-8")
    write(str(tmp_path / "logs" / "run.jsonl"), start_event(tmp_path, pid=worker, task="review.md", owner=str(path).replace("\\", "/"), loop=loops.pid))
    yield path, loops, worker, tmp_path
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(loops.pid)], capture_output=True) if os.name == "nt" else loops.kill()


@pytest.mark.parametrize("how", [("stop", "run"), ("cancel", "r/a")])
def test_stop_ends_the_whole_task_and_says_so_in_its_file(running, how):
    path, loops, worker, folder = running
    assert dashboard.act(*how) == (True, "stopped: nothing starts again unless you say Try again")
    loops.wait(timeout=15)
    task = dashboard.load_task(str(path))
    assert (task["status"], task["reason"], task["pid"]) == ("cancelled", "you stopped it", "")
    assert not (folder / "run_worker.py.next").exists()
    assert "run_worker" not in (dashboard.command_line(worker) or "")
    assert dashboard.act("retry", "r/a")[0] and dashboard.load_task(str(path))["status"] == "todo"


def test_stop_never_ends_the_watcher_or_a_program_with_a_reused_number(running):
    path, loops, worker, folder = running
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "loop.py", "--watch", "--task", str(path)])
    try:
        dashboard.set_status(str(path), "running", pid=other.pid)
        assert dashboard.act("cancel", "r/a") == (False, "its process is already gone")
        assert other.poll() is None and dashboard.load_task(str(path))["status"] == "running"
    finally:
        other.kill()


def test_a_task_being_diagnosed_can_be_cancelled(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)
    (repo / "tasks").mkdir(exist_ok=True)
    path = repo / "tasks" / "a.md"
    path.write_text("---\ntitle: a\nstatus: diagnosing\n---\nx\n", encoding="utf-8")
    assert dashboard.act("cancel", "r/a")[0] and dashboard.load_task(str(path))["status"] == "cancelled"


def test_rerun_repeats_the_recorded_command(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    (tmp_path / "t.md").write_text("task")
    write(str(tmp_path / "logs" / "bad.jsonl"), start_event(tmp_path, ponytail=False, session="s1"),
          {"type": "agentops_end", "status": "done"}, {"type": "agentops_gate", "ok": False})
    started = []
    monkeypatch.setattr(dashboard.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw["env"])))
    assert dashboard.act("rerun", "bad") == (True, "started")
    cmd, env = started[0]
    assert cmd[2:] == ["--worktree", str(tmp_path), "--task", str(tmp_path / "t.md"), "--tier", "cheap",
                       "--no-ponytail"]
    assert env["AGENTOPS_SESSION_ID"] == "s1"


def test_actions_need_the_page_token(monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    monkeypatch.setattr(dashboard, "PORT", server.server_port)
    called = []
    monkeypatch.setattr(dashboard, "act", lambda *a: called.append(a) or (True, "ok"))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(headers):
        c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        c.request("POST", "/api/stop", body='{"id": "x"}', headers=headers)
        return c.getresponse().status

    try:
        host = f"127.0.0.1:{server.server_port}"
        assert post({}) == 403 and post({"X-Token": "guess"}) == 403
        assert post({"X-Token": dashboard.TOKEN, "Host": "evil.test"}) == 403 and called == []
        assert post({"X-Token": dashboard.TOKEN, "Host": host}) == 200 and called == [("stop", "x", None)]
    finally:
        server.shutdown()


def test_state_links_worker_to_its_session(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    write(str(tmp_path / "claude" / "p" / "s1.jsonl"), assistant("end_turn", text("ok")))
    sub = tmp_path / "claude" / "p" / "s1" / "subagents" / "agent-a1.jsonl"
    write(str(sub), assistant("tool_use", tool("SubagentHandback", report="found 2")))
    (sub.parent / "agent-a1.meta.json").write_text('{"description": "Bug review", "finished": true}')
    for name, session in (("in-s1", "s1"), ("loose", None)):
        write(str(tmp_path / "logs" / f"{name}-20260101-000000.jsonl"),
              {"type": "agentops_start", "model": "m", "at": "2026-01-01T00:00:00", "title": name,
               "worktree": name, "session": session})
    write(str(tmp_path / "logs" / "paid-20260101-000000.jsonl"),
          {"type": "agentops_start", "model": "a/m", "at": "2026-01-01T00:00:00", "title": "paid", "worktree": "p",
           "session": "s1"}, {"type": "step_finish", "part": {"type": "step-finish", "cost": 0.25}})
    data = dashboard.state()
    tasks = data["tasks"]
    assert tasks[0]["cost"] == 0.25 and tasks[0]["tokens"] == 20 and data["claude"]["claude-x"]["out"] == 20
    assert [t["id"] for t in tasks] == ["s1", "standalone-workers"]
    assert sorted((a["title"], a["role"]) for a in tasks[0]["agents"]) == [("Bug review", "Reviews"),
                                                                        ("in-s1", "Coding"), ("paid", "Coding")]
    assert [t["handovers"] for t in tasks] == [[], []]
    assert [a["returned"] for a in tasks[0]["agents"] if a["title"] == "Bug review"] == ["found 2"]
    assert sorted(l["name"] for l in tasks[0]["lanes"]) == ["in-s1", "p"]
    assert [l["name"] for l in tasks[1]["lanes"]] == ["loose"]


def test_an_unreadable_transcript_does_not_hide_the_others(tmp_path, monkeypatch):
    """Windows lists a file whose path is over 260 characters but cannot open it."""
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    project = tmp_path / "claude" / "p"
    for path in ("s1.jsonl", "too-long.jsonl", "s1/subagents/agent-a1.jsonl", "s1/subagents/agent-too-long.jsonl"):
        write(str(project / path), assistant("end_turn", text("ok")))
    getmtime = os.path.getmtime

    def listed_but_missing(path):
        if "too-long" in str(path):
            raise FileNotFoundError(path)
        return getmtime(path)

    monkeypatch.setattr(os.path, "getmtime", listed_but_missing)
    tasks = claude_code.sessions(24, time.time())
    assert list(tasks) == ["s1"]
    assert [a["id"] for a in tasks["s1"]["agents"]] == ["agent-a1"]


def test_session_lists_its_pull_requests(tmp_path, monkeypatch):
    def link(url, n):
        return {"type": "pr-link", "prUrl": url, "prNumber": n, "prRepository": "me/repo"}
    main = str(tmp_path / "claude" / "p" / "s1.jsonl")
    write(main, {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": "go"}},
          assistant("end_turn", text("ok")),
          link("https://github.com/me/repo/pull/7", 7), link("https://github.com/me/repo/pull/7", 7),
          link("javascript:alert(1)", 8))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    [task] = dashboard.state()["tasks"]
    assert task["prs"] == [{"url": "https://github.com/me/repo/pull/7", "label": "repo#7"}]


def test_session_links_the_issue_it_is_on(tmp_path, monkeypatch):
    main = str(tmp_path / "claude" / "p" / "s1.jsonl")
    write(main, {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "cwd": "C:/w", "message": {"content": "do issue #3"}})
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(common, "repo_of", lambda cwd: hosts.parse("https://github.com/me/here") if cwd == "C:/w" else None)

    def issue():
        write(main, assistant("tool_use", text("ok")))
        return dashboard.state()["tasks"][0]["issue"]

    assert issue() == {"url": "https://github.com/me/here/issues/3", "label": "here#3"}
    write(main, assistant("tool_use", tool("Bash", command="gh issue view 9 -R me/other"), mid="m2"))
    assert issue() == {"url": "https://github.com/me/other/issues/9", "label": "other#9"}
    write(main, assistant("tool_use", tool("Bash", command="gh issue list && gh pr view 12; echo 'run gh issue view 5 -R a/b'"), mid="m3"))
    assert issue()["label"] == "other#9"


def test_agent_log_is_longer_than_the_card(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    calls = [assistant("tool_use", tool("Bash", command=f"step {i}"), mid=f"m{i}") for i in range(30)]
    write(str(tmp_path / "claude" / "p" / "s1.jsonl"), {"type": "user", "timestamp": "2026-01-01T00:00:00Z",
          "message": {"content": "go"}}, assistant("end_turn", text("ok")))
    write(str(tmp_path / "claude" / "p" / "s1" / "subagents" / "agent-abc.jsonl"),
          {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": "go"}}, *calls)
    write(str(tmp_path / "logs" / "task-20260101-000000.jsonl"), *[
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"input": {"filePath": f"f{i}"}}}}
        for i in range(30)])
    [agent] = dashboard.state()["tasks"][0]["agents"]
    assert agent["id"] == "agent-abc" and len(agent["events"]) == 8
    assert len(dashboard.agent_log("agent-abc")) == 30
    assert len(dashboard.agent_log("task-20260101-000000")) == 30
    assert dashboard.agent_log("../../etc/passwd") == []


def test_handovers_carry_the_review_notes(tmp_path):
    notes = tmp_path / "review.md"
    notes.write_text("Fix the off-by-one", encoding="utf-8")

    def run(start, **more):
        return dict({"worktree": str(tmp_path / "wt"), "title": "code", "revision": False, "gate": True,
                     "seconds": 10, "start": start, "models": [{"name": "m1", "status": "done"}]}, **more)
    runs = [run(100), run(200, revision=True, notes=str(notes)),
            run(300, title="review", gate=None, report="Token is logged")]
    got = {h["what"]: h["notes"] for h in dashboard.handovers(runs, [(400, str(tmp_path / "wt" / "a.py"))])}
    assert got == {"sent back to the coder": "Fix the off-by-one", "Claude took over": "Token is logged"}


def test_notes_show_the_plain_summary():
    notes = ("# Review\n\n## In plain words\n- The version could go **backwards**.\n- A missing file crashed it.\n\n"
             "## Details\n1. `finish.py:10` compares strings")
    assert dashboard.readable(notes) == ("2 problems to fix:\n• The version could go backwards.\n"
                                         "• A missing file crashed it.")
    old = "# Review: thing\n\n## Findings\n1. **Bug** in `a.py`\n- keeps __init__.py"
    assert dashboard.readable(old) == "Review: thing\n\nFindings\n1. Bug in a.py\n• keeps __init__.py"


def test_waiting_session_says_what_to_do_and_where(tmp_path, monkeypatch):
    say = ("Long preamble.\n\nThe page is ready: [preview](https://example.com/p) and http://127.0.0.1:8777.\n\n"
           "Should I merge it?")
    write(str(tmp_path / "claude" / "p" / "s1.jsonl"),
          {"type": "user", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": "go"}},
          assistant("end_turn", text(say)))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    [task] = dashboard.state()["tasks"]
    assert task["action"] == {"text": "The page is ready: preview and http://127.0.0.1:8777.\n\nShould I merge it?",
                              "links": ["https://example.com/p", "http://127.0.0.1:8777"]}


def test_final_review_is_flagged_until_something_is_edited(tmp_path):
    path = str(tmp_path / "s.jsonl")
    write(path, assistant("tool_use", tool("Skill", skill="thermo-nuclear-review")))
    assert claude_code.tail(path)["reviewing"]
    write(path, assistant("tool_use", tool("Edit", file_path="a.py"), mid="m2"))
    assert not claude_code.tail(path)["reviewing"]


def test_pipeline_stage_of_a_session():
    def task(**more):
        return dict({"agents": [], "prs": [], "coded": False, "state": "waiting", "final_review": False}, **more)

    def agent(role, state, start=1):
        return {"role": role, "state": state, "start": start, "title": "t", "handed": "folder wt"}

    at = dashboard.pipeline
    assert at(task()) == {"stage": None, "kind": "idle"}                      # a chat: no track
    assert at(task(state="working")) == {"stage": 0, "kind": "planning"}
    assert at(task(state="working", coded=True)) == {"stage": 1, "kind": "coding"}
    assert at(task(agents=[agent("Coding", "passed"), agent("Reviews", "reviewing")])) == {"stage": 2, "kind": "reviewing"}
    assert at(task(state="working", final_review=True)) == {"stage": 2, "kind": "reviewing"}
    assert at(task(agents=[agent("Coding", "checks")])) == {"stage": 3, "kind": "checks"}
    assert at(task(agents=[agent("Coding", "checks failed")])) == {"stage": 3, "kind": "failed"}
    assert at(task(prs=[{}], coded=True)) == {"stage": 4, "kind": "pr"}


def test_taskfiles_lists_only_files_with_a_status_and_drops_foreign_results(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    folder = repo / "tasks" / "agentops"
    folder.mkdir(parents=True)
    logs = tmp_path / "logs"
    logs.mkdir()
    inside = logs / "loop-a.md"
    inside.write_text("x", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("x", encoding="utf-8")
    (folder / "a.md").write_text("---\ntitle: A\nstatus: todo\nfrom: s1\n---\nbody\n", encoding="utf-8")
    (folder / "b.md").write_text("---\ntitle: B\n---\nbody\n", encoding="utf-8")
    (folder / "c.md").write_text(f"---\ntitle: C\nstatus: blocked\nreason: boom\nresult: {outside}\n---\nbody\n",
                                 encoding="utf-8")
    (folder / "d.md").write_text(f"---\ntitle: D\nstatus: done\nresult: {inside}\n---\nbody\n", encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "load", lambda: {"repos": {"r": {"path": str(repo), "tasks": str(repo / "tasks")}},
                                                           "task_types": {"investigation": {}}})
    files = {t["name"]: t for t in dashboard.state(24)["taskfiles"]}
    assert list(files) == ["agentops/a", "agentops/c", "agentops/d"]
    assert files["agentops/a"]["from"] == "s1"
    assert files["agentops/c"]["reason"] == "boom" and files["agentops/c"]["result"] == ""
    assert files["agentops/d"]["result"] == str(inside)


def test_taskfiles_names_a_file_relative_to_a_tasks_folder_outside_the_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    outside = tmp_path / "tasks" / "r"
    outside.mkdir(parents=True)
    (outside / "a.md").write_text("---\ntitle: A\nstatus: todo\n---\nbody\n", encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "load", lambda: {"repos": {"r": {"path": str(repo), "tasks": str(outside)}}})
    assert [(t["repo"], t["name"]) for t in dashboard.state(24)["taskfiles"]] == [("r", "a")]


@pytest.mark.parametrize("error", [ValueError("config.yaml: repos"),
                                   AttributeError("'int' object has no attribute 'get'"),
                                   yaml.YAMLError("config.yaml: bad yaml")])
def test_a_bad_settings_file_still_gives_a_200_with_the_message(tmp_path, monkeypatch, error):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard.config, "PATH", str(tmp_path / "none.yaml"))
    monkeypatch.setattr(dashboard.config, "load", lambda *a: (_ for _ in ()).throw(error))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    monkeypatch.setattr(dashboard, "PORT", server.server_port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        c.request("GET", "/api/state")
        res = c.getresponse()
        body = json.loads(res.read())
    finally:
        server.shutdown()
    assert res.status == 200 and body["settings_error"] == str(error) and body["taskfiles"] == []


def test_the_settings_in_the_state_never_contain_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    path = tmp_path / "config.yaml"
    path.write_text("""
azure_devops:
  token: fake-azure-token
mcp_servers:
  docs:
    type: local
    command: [srv]
    environment: {DOCS_KEY: fake-mcp-secret}
    allow: [read]
roles:
  coder:
    tools:
      docs:
        type: local
        command: [docs]
        environment: {API_KEY: fake-tools-secret}
task_types:
  investigation:
    tools: [docs]
repos:
  shop:
    path: C:/shop
    settings:
      pull_requests: auto
""", encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "PATH", str(path))
    data = dashboard.state(24)
    text = json.dumps(data)
    for secret in ("fake-azure-token", "fake-mcp-secret", "fake-tools-secret"):
        assert secret not in text
    assert "task_types.investigation.models" in {r["setting"] for r in data["settings"]["scopes"][0]["rows"]}
    [_, shop] = data["settings"]["scopes"]
    assert shop["name"] == "shop" and shop["differs"] is True
    assert shop["place"] == [
        {"setting": "path", "value": os.path.abspath("C:/shop"), "source": "your settings"},
        {"setting": "tasks", "value": os.path.join(os.path.abspath("C:/shop"), "tasks"), "source": "your settings"}]
    assert [(r["setting"], r["value"], r["source"]) for r in shop["rows"] if r["set"]] == [("pull_requests", "auto", "this repository")]


def test_a_bad_repository_setting_does_not_blank_the_board(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    path = tmp_path / "config.yaml"
    path.write_text("repos:\n  shop:\n    path: C:/shop\n    settings:\n      roles: {coder: {harness: cursor}}\n",
                    encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "PATH", str(path))
    data = dashboard.state(24)
    assert data["repos"] == ["shop"] and data["settings"] is None
    assert "roles.coder.harness must be one of" in data["settings_error"]


def test_a_bad_repository_setting_shows_beside_the_warnings(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    path = tmp_path / "config.yaml"
    path.write_text("unknown_key: 1\nrepos:\n  shop:\n    path: C:/shop\n"
                    "    settings:\n      roles: {coder: {harness: cursor}}\n", encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "PATH", str(path))
    data = dashboard.state(24)
    assert data["settings"] is None
    assert "unknown setting unknown_key" in data["settings_error"]
    assert "roles.coder.harness must be one of" in data["settings_error"]


def test_parallel_workers_become_lanes():
    def agent(role, state, start, seconds, worktree, task="", model="m", cost=0.0, revision=False):
        return {"role": role, "state": state, "start": start, "seconds": seconds, "worktree": worktree,
                "task": task, "model": model, "cost": cost, "revision": revision}

    lanes = dashboard.lanes
    alone = lanes([agent("Coding", "passed", 0, 10, "wt05", "05-floor-defenses"),
                   agent("Reviews", "done", 20, 10, "wt05", "review")])
    assert [l["name"] for l in alone] == ["05-floor-defenses"]
    apart = lanes([agent("Coding", "passed", 0, 10, "wt05", "05-floor-defenses"),
                   agent("Coding", "passed", 1000, 10, "wt06", "06-start-menu")])
    assert [l["name"] for l in apart] == ["06-start-menu"]       # only the latest batch
    late = lanes([agent("Coding", "passed", 0, 10, "wt05"), agent("Coding", "coding", 130, 10, "wt04")])
    assert [l["name"] for l in late] == ["wt05", "wt04"]      # started 2 minutes after: still the same batch
    agents = [
        agent("Coding", "passed", 0, 100, "wt05", "05-floor-defenses", model="m5", cost=0.02),
        agent("Reviews", "done", 110, 90, "wt05", "review", model="r5", cost=0.03),
        agent("Coding", "passed", 0, 90, "wt06", "06-start-menu", model="m6", cost=0.01),
        agent("Reviews", "reviewing", 95, 205, "wt06", "review", model="r6"),
        agent("Coding", "checks failed", 50, 30, "wt07", "07-windows-export", model="m7"),
        agent("Coding", "passed", -1000, 100, "wt02", "02-old", model="m2"),
    ]
    got = lanes(agents)
    assert [(l["name"], l["state"], l["stage"], l["kind"]) for l in got] == [
        ("05-floor-defenses", "reviewed", 2, "idle"),
        ("06-start-menu", "reviewing", 2, "reviewing"),
        ("07-windows-export", "checks failed", 3, "failed"),
    ]
    assert got[0]["cost"] == 0.05

    revised = [
        agent("Coding", "passed", 0, 10, "wt05", "05-floor-defenses"),
        agent("Reviews", "done", 15, 10, "wt05", "review"),
        agent("Coding", "checks", 30, 10, "wt05", "05-floor-defenses", revision=True),
        agent("Coding", "passed", 40, 10, "wt06", "06-start-menu"),
    ]
    got = lanes(revised)
    assert len(got) == 2 and got[0]["rounds"] == 1 and got[1]["rounds"] == 0
    assert (got[0]["state"], got[0]["stage"], got[0]["kind"]) == ("checks", 3, "checks")

    subagent = {"role": "Reviews", "state": "reviewing", "start": 0, "model": "m"}
    got = lanes([subagent, agent("Coding", "passed", 0, 10, "wt05"), agent("Coding", "passed", 0, 10, "wt06")])
    assert [l["name"] for l in got] == ["wt05", "wt06"]


def test_each_step_of_a_lane_names_the_run_behind_it():
    def run(role, state, start, rid):
        return {"role": role, "state": state, "start": start, "seconds": 5, "worktree": "wt", "task": "a", "model": "m",
                "cost": 0, "revision": False, "id": rid}

    def steps(*agents):
        return [(s["name"], s["state"], s["id"]) for s in dashboard.lanes(list(agents))[0]["steps"]]

    code, review = run("Coding", "passed", 0, "c1"), run("Reviews", "done", 10, "r1")
    assert steps(run("Coding", "coding", 0, "c1")) == [("Code", "live", "c1"), ("Review", "todo", None), ("Checks", "todo", None)]
    assert steps(code, review) == [("Code", "done", "c1"), ("Review", "done", "r1"), ("Checks", "done", "c1")]
    assert steps(run("Coding", "checks failed", 0, "c1"))[2] == ("Checks", "failed", "c1")
    assert steps(run("Coding", "failed", 0, "c1"))[0] == ("Code", "failed", "c1")
    # sent back to the coder: the earlier review can still be read, but it is not this round's
    assert steps(code, review, run("Coding", "coding", 20, "c2")) == [
        ("Code", "live", "c2"), ("Review", "todo", "r1"), ("Checks", "todo", None)]


def test_a_question_is_a_lane_with_its_answer_and_review():
    def run(role, state, start, rid, title):
        return {"role": role, "state": state, "start": start, "seconds": 5, "worktree": "tmp1", "model": "m", "cost": 0, "id": rid,
                "title": title}
    ask = run("Helpers", "done", 0, "i1", "investigation: What happens at night?")
    [lane] = dashboard.lanes([ask, run("Reviews", "done", 9, "r1", "review of investigation: What happens at night?")])
    assert (lane["title"], lane["state"]) == ("What happens at night?", "done")
    assert [(s["name"], s["state"], s["id"]) for s in lane["steps"]] == [("Answer", "done", "i1"), ("Review", "done", "r1")]
    [lane] = dashboard.lanes([dict(ask, state="answering")])
    assert lane["state"] == "answering" and [s["state"] for s in lane["steps"]] == ["live", "todo"]


@pytest.mark.parametrize("status, live, shown", [
    ("done", False, "done"), ("blocked", False, "needs you"), ("cancelled", False, "cancelled"), ("todo", False, "queued"),
    ("running", False, "working"), ("diagnosing", False, "working"), ("", False, "reviewed"), ("done", True, "reviewing")])
def test_a_lane_ends_as_its_task_file_says(tmp_path, status, live, shown):
    file = tmp_path / "a.md"
    file.write_text(f"---\ntitle: A\nstatus: {status}\n---\nx\n", encoding="utf-8")
    lane = {"state": "reviewing" if live else "reviewed", "live": live, "kind": "idle",
            "steps": [{"name": "Review", "state": "todo", "id": "r1"}, {"name": "Checks", "state": "todo", "id": None}]}
    dashboard.settle(lane, str(file))
    assert lane["state"] == shown
    # the final check read the last fix, so no round is open any more
    assert [s["state"] for s in lane["steps"]] == ["done" if shown == "done" else "todo", "todo"]
    dashboard.settle(lane, str(tmp_path / "gone.md"))        # a task file that is gone changes nothing
    assert lane["state"] == shown


def test_the_line_of_a_session_links_each_stage_to_its_log():
    task = {"id": "s1", "prs": [{"url": "https://x/pull/1", "label": "x"}], "coded": True, "agents": [
        {"role": "Reviews", "id": "r1", "start": 1}, {"role": "Reviews", "id": "r2", "start": 2}],
        "pipeline": {"stage": 2, "kind": "reviewing"}}
    assert [(s["name"], s["state"], s.get("id"), s.get("url")) for s in dashboard.stages(task)] == [
        ("Plan", "done", "s1", None), ("Code", "done", "s1", None), ("Review", "live", "r2", None),
        ("Checks", "todo", None, None), ("PR", "todo", None, "https://x/pull/1")]
    # a pull request does not mean that anything was reviewed or checked here
    assert [s["state"] for s in dashboard.stages(dict(task, agents=[], pipeline={"stage": 4, "kind": "pr"}))] == [
        "done", "done", "todo", "todo", "done"]
    alone = dashboard.stages(dict(task, agents=[], pipeline={"stage": 2, "kind": "reviewing"}))      # Claude reviews itself
    assert (alone[2]["state"], alone[2]["id"]) == ("live", "s1")
    assert dashboard.stages(dict(task, pipeline={"stage": None, "kind": "idle"})) == []


def test_branch_summary_is_plain_words():
    gist = dashboard.gist
    title = "Garden Planner 08 - watering progress bar, hide the empty event log"
    assert gist(title) == "watering progress bar, hide the empty event log"
    assert gist("Dashboard - parallel lanes") == "Dashboard - parallel lanes"
    report = "Done. Both checks pass (72 passed).\n\n## What changed\n\n**`scripts/plant_unit.gd`**\n- Plants now sway."
    assert gist(title, report) == "Plants now sway."
    assert gist(title, "Done.\n\n**Summary**\n") == "watering progress bar, hide the empty event log"
    assert gist(title, "- BuildGrid.BUILDINGS: added flags\n- move_to reports arrival") == gist(title)    # code-speak
    coder = {"role": "Coding", "state": "coding", "start": 0, "seconds": 10, "worktree": "wt1", "task": "01",
             "model": "m", "cost": 0.0, "revision": False, "summary": "walls"}
    assert [l["summary"] for l in dashboard.lanes([coder, dict(coder, worktree="wt2", summary="")])] == ["walls", ""]


def blocked_report(tmp_path, name="loop-demo-20261216-120000", status="blocked", **paths):
    wt, repo, task = (paths.get(k, tmp_path / k) for k in ("wt", "repo", "task.md"))
    for folder in (wt, repo):
        os.makedirs(folder, exist_ok=True)
    if not os.path.exists(task):
        open(task, "w", encoding="utf-8").write("---\ntitle: Demo page\nallowed: *\nchecks:\ntier: cheap\n---\nDo it.\n")
    os.makedirs(tmp_path / "logs", exist_ok=True)
    (tmp_path / "logs" / f"{name}.md").write_text(
        f"# loop: demo\n\n- status: **{status}**\n- message: verdict: VERDICT: FAIL\nThe page works.\n"
        f"QUESTION: sidebar or tabs?\n- branch: `factory/demo`\n- worktree: `{wt}`\n- repo: `{repo}`\n"
        f"- task: `{task}`\n\n## Review findings\n\nNO FINDINGS\n\n## Verdict\n\nVERDICT: FAIL\n"
        f"QUESTION: sidebar or tabs?\n", encoding="utf-8")
    return name


def test_blocked_tasks_wait_for_an_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    old = blocked_report(tmp_path, "loop-demo-20261216-110000")
    new = blocked_report(tmp_path)
    blocked_report(tmp_path, "loop-done-20261216-120000", status="ready")
    blocked_report(tmp_path, "loop-gone-20261216-120000", wt=tmp_path / "missing")
    os.rmdir(tmp_path / "missing")
    items = dashboard.blocked_tasks()
    assert [b["id"] for b in items] == [new] and old != new
    assert items[0]["title"] == "Demo page" and items[0]["questions"] == ["sidebar or tabs?"]
    assert "The page works." in items[0]["message"] and "- branch" not in items[0]["message"]


def test_a_block_that_quotes_the_worker_still_waits(tmp_path, monkeypatch):
    """The message can hold the worker's own result, which has a status line too: the report's own line counts."""
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    rid = blocked_report(tmp_path)
    path = tmp_path / "logs" / f"{rid}.md"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "- message: verdict: VERDICT: FAIL\n", "- message: worker: # Demo\n\n- status: **FAIL: gate**\n"
        "- task: `x.md` (revision round)\n- worktree: `gone`\n"), encoding="utf-8")
    assert [b["id"] for b in dashboard.blocked_tasks()] == [rid]


@pytest.mark.parametrize("status, waits", [("blocked", True), ("done", False), ("running", False), ("todo", False),
                                           ("diagnosing", False), ("cancelled", False)])
def test_a_task_that_went_on_no_longer_waits(tmp_path, monkeypatch, status, waits):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    blocked_report(tmp_path)
    (tmp_path / "task.md").write_text(f"---\ntitle: Demo page\nstatus: {status}\n---\nDo it.\n", encoding="utf-8")
    assert bool(dashboard.blocked_tasks()) is waits


def test_answer_resumes_the_loop_once(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    rid = blocked_report(tmp_path)
    started = []
    monkeypatch.setattr(dashboard.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    assert dashboard.act("answer", rid, "  ")[0] is False
    assert dashboard.act("answer", rid, "x" * 8001)[0] is False
    assert dashboard.act("answer", "../" + rid, "tabs")[0] is False and started == []
    assert dashboard.act("answer", rid, "Tabs, please.") == (True, "continuing with your answer")
    notes = tmp_path / "logs" / f"answer-{rid}.md"
    assert started[0][1:] == [os.path.join(str(tmp_path), "loop.py"), "--repo", str(tmp_path / "repo"),
                              "--task", str(tmp_path / "task.md"), "--resume", "--notes", str(notes)]
    text = notes.read_text(encoding="utf-8")
    assert "sidebar or tabs?" in text and "Tabs, please." in text
    assert dashboard.blocked_tasks() == []
    assert dashboard.act("answer", rid, "again")[0] is False and len(started) == 1


def test_answer_refuses_while_a_worker_runs_there(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    rid = blocked_report(tmp_path)
    write(str(tmp_path / "logs" / "live.jsonl"), start_event(tmp_path / "wt"))
    monkeypatch.setattr(dashboard.subprocess, "Popen", lambda cmd, **kw: 1 / 0)
    assert dashboard.act("answer", rid, "tabs") == (False, "a worker is already running in that folder")


def test_answer_to_a_tracked_task_goes_to_the_watcher(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    task = tmp_path / "task.md"
    task.write_text("---\ntitle: Demo page\nallowed: *\nchecks:\ntier: cheap\nstatus: blocked\nreason: verdict\n---\nDo it.\n",
                    encoding="utf-8")
    rid = blocked_report(tmp_path)
    monkeypatch.setattr(dashboard.subprocess, "Popen", lambda cmd, **kw: 1 / 0)
    ok, message = dashboard.act("answer", rid, "Tabs.")
    assert ok and message.startswith("queued")
    head = dashboard.load_task(str(task))
    assert head["status"] == "todo" and head["reason"] == ""
    assert head["resume"] == os.path.join(str(tmp_path), "logs", f"answer-{rid}.md")


def kind_of(tmp_path, name, *start, **fields):
    log = str(tmp_path / (name + ".jsonl"))
    write(log, {"type": "agentops_start", "model": "p/m", "at": "2026-01-01T00:00:00", **fields})
    return dashboard.parse(log)["kind"]


def test_run_kind_is_recorded_or_inferred(tmp_path):
    assert kind_of(tmp_path, "a-20260101-000000", kind="investigation", title="t", answer=True) == "investigation"
    assert kind_of(tmp_path, "b-20260101-000000", kind="Development", title="t") == "development"
    assert kind_of(tmp_path, "c-20260101-000000", kind="learning", title="learn: x", answer=True) == "learning"
    # older logs: ask.py titles carry the task type, run_worker.py logs carry the task file
    assert kind_of(tmp_path, "d-20260101-000000", title="support: how do I", answer=True) == "support"
    assert kind_of(tmp_path, "e-20260101-000000", title="review of investigation: why", answer=True) == "investigation"
    assert kind_of(tmp_path, "f-20260101-000000", title="Fix it", task="t.md", tier="cheap") == "development"
    assert kind_of(tmp_path, "learn-20260101-000000", title="x", answer=True) == "unknown"   # a title without a type
    assert kind_of(tmp_path, "learn-20260101-000001", title="x") == "learning"
    # no type, nothing to infer it from
    assert kind_of(tmp_path, "g-20260101-000000", title="something") == "unknown"
    assert kind_of(tmp_path, "h-20260101-000000", title="a long answer without a type name", answer=True) == "unknown"


def test_state_lists_the_kinds_of_a_session(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    write(str(tmp_path / "logs" / "w-20260101-000000.jsonl"),
          {"type": "agentops_start", "model": "p/m", "at": "2026-01-01T00:00:00", "title": "T", "task": "t.md",
           "kind": "development", "session": "s1"})
    write(str(tmp_path / "logs" / "support-20260101-000000.jsonl"),
          {"type": "agentops_start", "model": "p/m", "at": "2026-01-01T00:01:00", "title": "support: q",
           "answer": True, "session": "s1"})
    monkeypatch.setattr(dashboard.claude_code, "sessions", lambda *a: {})
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a: {})
    for name in os.listdir(tmp_path / "logs"):
        os.utime(tmp_path / "logs" / name)
    task = dashboard.read_state(10 ** 6)["tasks"][0]
    assert task["kinds"] == ["development", "support"]
    assert {a["kind"] for a in task["agents"]} == {"development", "support"}


def test_page_escapes_the_kind_it_shows():
    assert "esc(kind in KINDS ? kind : 'other')" in dashboard.PAGE and "esc(KINDS[kind] ||" in dashboard.PAGE


def test_stop_kills_a_learner_run(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    fake = tmp_path / "learn.py"
    fake.write_text("import time\ntime.sleep(60)\n")
    learner = subprocess.Popen([sys.executable, str(fake)])
    try:
        write(str(tmp_path / "logs" / "learn-20260101-000000.jsonl"),
              start_event(tmp_path, pid=learner.pid, answer=True, kind="learning"))
        assert dashboard.act("stop", "learn-20260101-000000") == (True, "stopped")
        learner.wait(timeout=15)
    finally:
        learner.kill()


def test_page_names_both_filters_when_both_are_on():
    assert "const only = [filter, kindFilter && (KINDS[kindFilter] || kindFilter)]" in dashboard.PAGE


def task_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr(dashboard.config, "load", lambda: {"repos": {"r": {"path": str(repo), "tasks": str(repo / "tasks")}},
                                                           "task_types": {"investigation": {}}})
    return repo


def test_retry_and_cancel_change_the_task_file(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)
    folder = repo / "tasks"
    folder.mkdir()
    (folder / "blocked.md").write_text("---\ntitle: B\nstatus: blocked\nreason: boom\n---\nbody\n", encoding="utf-8")
    (folder / "todo.md").write_text("---\ntitle: T\nstatus: todo\n---\nbody\n", encoding="utf-8")
    (folder / "done.md").write_text("---\ntitle: D\nstatus: done\n---\nbody\n", encoding="utf-8")
    assert dashboard.act("retry", "r/nope")[0] is False and dashboard.act("retry", "blocked")[0] is False
    assert dashboard.act("cancel", "r/nope")[0] is False
    ok, message = dashboard.act("retry", "r/blocked")
    assert ok and message.startswith("queued")
    head = dashboard.load_task(str(folder / "blocked.md"))
    assert head["status"] == "todo" and head["reason"] == ""
    assert dashboard.act("retry", "r/todo")[0] is False              # wrong state
    assert dashboard.act("cancel", "r/done")[0] is False
    assert dashboard.act("cancel", "r/todo") == (True, "cancelled")
    assert dashboard.load_task(str(folder / "todo.md"))["status"] == "cancelled"
    assert dashboard.act("cancel", "r/todo")[0] is False
    assert dashboard.act("retry", "r/todo")[0] is True              # a cancelled task can be retried
    assert dashboard.load_task(str(folder / "todo.md"))["status"] == "todo"


def test_new_task_writes_a_todo_file_and_refuses_bad_input(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)         # no tasks folder yet: it must be made
    fields = dict(repo="r", name="new-one", title="New one", allowed="dashboard.py",
                  checks="python -m pytest -q tests | python -m ruff check .", tier="cheap", body="Do it.")
    ok, message = dashboard.act("new_task", "", **fields)
    assert ok and message.startswith("created")
    head = dashboard.load_task(str(repo / "tasks" / "new-one.md"))
    assert (head["title"], head["allowed"], head["tier"], head["status"], head["from"]) == \
        ("New one", ["dashboard.py"], "cheap", "todo", "dashboard")
    assert head["checks"] == ["python -m pytest -q tests", "python -m ruff check ."]
    assert head["body"] == "Do it."
    assert dashboard.act("new_task", "", **fields)[0] is False               # existing file
    for name in ("../escape", "a/b", "a b", ""):
        assert dashboard.act("new_task", "", **dict(fields, name=name))[0] is False
    assert dashboard.act("new_task", "", **dict(fields, name="x", repo="other"))[0] is False
    assert dashboard.act("new_task", "", **dict(fields, name="x", allowed=" "))[0] is False       # could never pass the gate
    assert dashboard.act("new_task", "", **dict(fields, name="x", title="Fix the --- line"))[0] is False
    assert not (tmp_path / "escape.md").exists() and not (repo / "tasks" / "x.md").exists()


def test_new_task_can_be_a_question_without_files(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)
    ok, message = dashboard.act("new_task", "", repo="r", name="why", title="Why?", type="investigation", body="Find out.")
    assert ok, message
    assert dashboard.load_task(str(repo / "tasks" / "why.md"))["type"] == "investigation"
    assert dashboard.act("new_task", "", repo="r", name="y", title="Y", type="nonsense", body="")[0] is False


def test_a_plan_is_started_as_a_whole(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)
    folder = repo / "tasks" / "export"
    folder.mkdir(parents=True)
    (folder / "PLAN.md").write_text("# the plan", encoding="utf-8")
    for name in ("export-a", "export-b"):
        (folder / f"{name}.md").write_text(f"---\ntitle: {name}\nstatus: planned\n---\nx\n", encoding="utf-8")
    ok, message = dashboard.act("start", "r/export/export-a")
    assert ok and message.startswith("2 tasks queued")
    assert [dashboard.load_task(str(folder / f"export-{x}.md"))["status"] for x in "ab"] == ["todo", "todo"]
    assert dashboard.act("start", "r/export/export-a")[0] is False


def test_start_on_a_task_of_no_plan_starts_only_that_one(tmp_path, monkeypatch):
    repo = task_repo(tmp_path, monkeypatch)
    folder = repo / "tasks" / "ideas"
    folder.mkdir(parents=True)
    for name, after in (("one", ""), ("two", "after: one\n"), ("three", "")):
        (folder / f"{name}.md").write_text(f"---\ntitle: {name}\nstatus: planned\n{after}---\nx\n", encoding="utf-8")
    status = lambda: [dashboard.load_task(str(folder / f"{x}.md"))["status"] for x in ("one", "two", "three")]
    ok, message = dashboard.act("start", "r/ideas/three")
    assert ok and message.startswith("1 task queued") and status() == ["planned", "planned", "todo"]
    ok, message = dashboard.act("start", "r/ideas/two")
    assert ok and "after one" in message and status() == ["planned", "todo", "todo"]


def test_the_page_offers_to_start_each_task_that_is_in_no_plan():
    assert "status === 'planned' && (!t.plan || first(t))" in dashboard.PAGE
    assert "start_one: 'Start this task?" in dashboard.PAGE


def test_open_pr_needs_a_ready_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    (tmp_path / "wt").mkdir()
    write(str(tmp_path / "logs" / "run.jsonl"), start_event(tmp_path / "wt"),
          {"type": "agentops_end", "status": "done"}, {"type": "agentops_gate", "ok": True})
    marker = tmp_path / "ready.json"
    monkeypatch.setattr(dashboard.open_pr, "_marker", lambda worktree: str(marker))
    opened = []
    monkeypatch.setattr(dashboard.open_pr, "open_pr",
                        lambda worktree: opened.append(worktree) or "https://example.com/pr/1")
    assert dashboard.act("open_pr", "run") == (False, "this run was not marked ready") and opened == []
    assert dashboard.act("open_pr", "nope")[0] is False
    marker.write_text("{}", encoding="utf-8")
    assert dashboard.act("open_pr", "run") == (True, "https://example.com/pr/1")
    assert opened == [str(tmp_path / "wt")]


def test_fix_notes_start_a_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    (tmp_path / "wt").mkdir()
    (tmp_path / "logs").mkdir()
    task = tmp_path / "t.md"
    task.write_text("---\ntitle: T\n---\nbody\n", encoding="utf-8")
    write(str(tmp_path / "logs" / "bad.jsonl"), start_event(tmp_path / "wt", task=str(task)),
          {"type": "agentops_end", "status": "done"}, {"type": "agentops_gate", "ok": False})
    write(str(tmp_path / "logs" / "ok.jsonl"), start_event(tmp_path / "wt", task=str(task)),
          {"type": "agentops_end", "status": "done"}, {"type": "agentops_gate", "ok": True})
    write(str(tmp_path / "logs" / "old.jsonl"), start_event(tmp_path / "wt", task=str(task)),
          {"type": "agentops_end", "status": "done"})
    old = str(tmp_path / "logs" / "old.jsonl")
    os.utime(old, (time.time() - 120, time.time() - 120))      # a finished run with no gate reads as done
    started = []
    monkeypatch.setattr(dashboard.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw["env"])))
    assert dashboard.act("fix", "missing", notes="x")[0] is False
    assert dashboard.act("fix", "ok", notes="x")[0] is False                 # passed: wrong state
    assert dashboard.act("fix", "bad", notes="  ")[0] is False
    assert dashboard.act("fix", "bad", notes="x" * 8001)[0] is False and started == []
    assert dashboard.act("fix", "bad", notes="Fix the off-by-one") == (True, "started")
    cmd, env = started[0]
    assert cmd[2:8] == ["--worktree", str(tmp_path / "wt"), "--task", str(task), "--tier", "cheap"]
    assert cmd[8] == "--notes" and cmd[9].startswith(str(tmp_path / "logs" / "notes-bad-"))
    assert open(cmd[9], encoding="utf-8").read().strip() == "Fix the off-by-one"
    assert env["AGENTOPS_SESSION_ID"] == ""
    assert dashboard.act("fix", "old", notes="again") == (True, "started")   # done can take notes too
    assert len(started) == 2


def board_with_sessions(tmp_path, monkeypatch, **sessions):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    (tmp_path / "logs").mkdir(exist_ok=True)
    for sid, says in sessions.items():
        write(str(tmp_path / "claude" / "p" / f"{sid}.jsonl"), assistant("end_turn", text(says)))


def test_a_closed_session_stays_away_until_it_is_reopened(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch, s1="Shall I go on?", s2="Done.")
    rid = blocked_report(tmp_path)
    (tmp_path / "task.md").write_text("---\ntitle: Demo page\nstatus: blocked\nfrom: s1\n---\nDo it.\n", encoding="utf-8")
    assert [b["id"] for b in dashboard.state()["blocked"]] == [rid]
    assert dashboard.act("close", "nope") == (False, "no such session")
    assert dashboard.act("close", "s1") == (True, "closed")

    data = dashboard.state()
    assert [t["id"] for t in data["tasks"]] == ["s2"] and data["blocked"] == []      # what it asked goes with it
    assert [(c["id"], c["title"]) for c in data["closed"]] == [("s1", "s1")]
    # new work does not bring it back, or notify
    write(str(tmp_path / "claude" / "p" / "s1.jsonl"), assistant("end_turn", text("And now, which one?"), mid="m2"))
    assert dashboard.new_alerts(dashboard.state()["tasks"], {}) == []

    assert dashboard.act("reopen", "s1") == (True, "reopened") and dashboard.act("reopen", "s1")[0] is False
    data = dashboard.state()
    assert {t["id"] for t in data["tasks"]} == {"s1", "s2"} and data["closed"] == [] and len(data["blocked"]) == 1


def test_closing_the_workers_without_a_session_keeps_new_ones(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch)

    def worker(name, at):
        write(str(tmp_path / "logs" / f"{name}-20260101-000000.jsonl"),
              {"type": "agentops_start", "model": "m", "at": at, "title": name, "worktree": name})
    worker("old", "2026-01-01T00:00:00")
    assert dashboard.act("close", "standalone-workers")[0]
    assert dashboard.state()["tasks"] == []
    worker("new", "2099-01-01T00:00:00")
    [group] = dashboard.state()["tasks"]
    assert group["id"] == "standalone-workers" and [a["title"] for a in group["agents"]] == ["new"]
    assert dashboard.act("reopen", "standalone-workers")[0]
    assert len(dashboard.state()["tasks"][0]["agents"]) == 2


def test_a_dismissed_question_is_gone_until_the_session_asks_another(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch, s1="Shall I go on?")
    rid = blocked_report(tmp_path)
    assert dashboard.state()["tasks"][0]["urgent"] is True
    assert dashboard.act("dismiss", "s1") == (True, "dismissed") and dashboard.act("dismiss", rid)[0]
    assert dashboard.act("dismiss", "nope") == (False, "nothing is waiting under that name")
    data = dashboard.state()
    assert data["tasks"][0]["urgent"] is False and data["blocked"] == [] and data["dismissed"] == 2
    write(str(tmp_path / "claude" / "p" / "s1.jsonl"), assistant("end_turn", text("Or this way?"), mid="m2"))
    data = dashboard.state()
    assert data["tasks"][0]["urgent"] is True and data["dismissed"] == 1
    assert dashboard.act("restore", "") == (True, "1 shown again")
    assert [b["id"] for b in dashboard.state()["blocked"]] == [rid]


def test_a_damaged_board_file_closes_nothing(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch, s1="Done.")
    for broken in ("{", "[]", '{"closed": 3}', '{"closed": {"s1": 3}, "dismissed": []}'):
        (tmp_path / "logs" / "board.json").write_text(broken, encoding="utf-8")
        assert [t["id"] for t in dashboard.state()["tasks"]] == ["s1"]


def test_an_agent_page_gets_the_whole_log_and_what_the_checks_said(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    write(str(tmp_path / "logs" / "w-20260101-000000.jsonl"), *[
        {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"input": {"filePath": f"f{i}"}}}}
        for i in range(900)])
    assert len(dashboard.agent_log("w-20260101-000000")) == 900
    assert dashboard.agent_result("w-20260101-000000") == ""
    (tmp_path / "logs" / "w-20260101-000000.result.md").write_text(
        "# T\n\n- status: **FAIL: gate**\n\n## Models\n- m: done\n\n## Gate: FAIL, 1 files changed\n- a.py\n\n"
        "## Checks\n- FAILED: `pytest`\n\n## Worker summary\n\nHi\n", encoding="utf-8")
    assert dashboard.agent_result("w-20260101-000000") == (
        "Gate: FAIL, 1 files changed\n- a.py\n\nChecks\n- FAILED: `pytest`")
    assert dashboard.agent_result("../w-20260101-000000") == ""


def test_several_sessions_close_at_once(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch, s1="Done.", s2="Done.", s3="Done.")
    assert dashboard.act("close", "s1,s3") == (True, "closed")
    assert [t["id"] for t in dashboard.state()["tasks"]] == ["s2"]


def test_a_worker_of_a_closed_session_stays_away_when_the_session_is_too_old_to_list(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch, s1="Done.")
    dashboard.act("close", "s1")
    os.remove(tmp_path / "claude" / "p" / "s1.jsonl")
    write(str(tmp_path / "logs" / "w-20260101-000000.jsonl"),
          {"type": "agentops_start", "model": "m", "at": "2026-01-01T00:00:00", "title": "w", "worktree": "w", "session": "s1"})
    assert dashboard.state()["tasks"] == []


def test_the_server_sends_the_page_and_an_agents_log(tmp_path, monkeypatch):
    board_with_sessions(tmp_path, monkeypatch)
    write(str(tmp_path / "logs" / "w-20260101-000000.jsonl"), start_event(tmp_path),
          {"type": "text", "part": {"type": "text", "text": "hi"}})
    server = http.server.HTTPServer(("127.0.0.1", 0), dashboard.Handler)
    monkeypatch.setattr(dashboard, "PORT", server.server_port)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        connection.request("GET", path)
        return connection.getresponse().read().decode()
    try:
        assert dashboard.TOKEN in get("/") and "__TOKEN__" not in get("/")
        assert json.loads(get("/api/log?id=w-20260101-000000")) == {"lines": ["says: hi"], "result": ""}
    finally:
        server.shutdown()


def test_a_session_in_a_worktree_is_filed_under_its_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    for sid, cwd in (("s1", "C:\\x\\shop\\.claude\\worktrees\\fix-1"), ("s2", "/x/shop"), ("s3", "/x/shop/.claude/worktrees/a/src")):
        write(str(tmp_path / "claude" / "p" / f"{sid}.jsonl"), dict(assistant("end_turn", text("ok")), cwd=cwd))
    assert {t["project"] for t in claude_code.sessions(24, time.time()).values()} == {"shop"}


def test_suggested_answers_are_read_from_the_report(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    rid = blocked_report(tmp_path)
    assert dashboard.blocked_tasks()[0]["options"] == []
    with open(tmp_path / "logs" / f"{rid}.md", "a", encoding="utf-8") as f:
        f.write("OPTION: Use tabs.\n- OPTION: Use a sidebar.\nOPTION: Use tabs.\n")
    assert dashboard.blocked_tasks()[0]["options"] == ["Use tabs.", "Use a sidebar."]


def test_loop_reports_date_the_waiting(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    now = dashboard.time.time()
    for name, status, age in (("loop-b-20261216-120000", "ready", 60), ("loop-a-20261216-110000", "blocked", 600),
                              ("loop-old-20261210-110000", "ready", 90 * 3600)):
        blocked_report(tmp_path, name, status=status)
        os.utime(tmp_path / "logs" / f"{name}.md", (now - age, now - age))
    got = dashboard.loop_reports()
    assert [(r["status"], r["worktree"]) for r in got] == [("blocked", str(tmp_path / "wt")), ("ready", str(tmp_path / "wt"))]


def test_state_puts_a_running_worker_on_the_timeline(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a: {})
    write(str(tmp_path / "logs" / "run.jsonl"), start_event(tmp_path / "wt"))
    line = dashboard.read_state(24)["timeline"]
    assert line["agent_count"] == 1 and [r["live"] for r in line["working"]] == [True] and line["needs"] == []


def test_the_last_request_of_a_session_is_dated(tmp_path):
    path = str(tmp_path / "s.jsonl")
    ask = lambda at, content: {"type": "user", "timestamp": at, "message": {"content": content}}
    write(path, ask("2026-12-16T10:00:00Z", "Build it"), ask("2026-12-16T11:00:00Z", "Now fix it"),
          ask("2026-12-16T12:00:00Z", "<system-reminder>not the user</system-reminder>"))
    hour = lambda: dashboard.dt.datetime.fromtimestamp(claude_code.tail(path)["turn"], dashboard.dt.timezone.utc).hour
    assert hour() == 11
    block = [{"type": "text", "text": "And now this"}]       # how the desktop app records what was typed
    write(path, dict(ask("2026-12-16T13:00:00Z", block), origin={"kind": "human"}),
          dict(ask("2026-12-16T14:00:00Z", block), isMeta=True), dict(ask("2026-12-16T15:00:00Z", "A summary"), isCompactSummary=True))
    assert hour() == 13


def test_an_opened_pull_request_is_no_longer_waited_for(tmp_path, monkeypatch):
    marker = tmp_path / "ready.json"
    monkeypatch.setattr(dashboard.open_pr, "_marker", lambda worktree: str(marker))
    assert dashboard.open_pr.waiting("wt") is False
    marker.write_text('{"commit": "abc"}', encoding="utf-8")
    assert dashboard.open_pr.waiting("wt") is True
    repo = type("Repo", (), {"host": "github"})()
    monkeypatch.setattr(dashboard.open_pr.hosts, "git", lambda wt, *a: "abc" if a[-1] == "HEAD" and len(a) == 2 else "factory/x")
    monkeypatch.setattr(dashboard.open_pr.gate, "changed_files", lambda wt: [])
    monkeypatch.setattr(dashboard.open_pr.hosts, "base_branch", lambda wt: "origin/main")
    monkeypatch.setattr(dashboard.open_pr.hosts, "repo_of", lambda wt: repo)
    monkeypatch.setattr(dashboard.open_pr, "_run", lambda *a: "")
    monkeypatch.setattr(dashboard.open_pr, "_github", lambda *a: "https://github.com/me/shop/pull/1")
    monkeypatch.setattr(dashboard.hosts, "unpushed", lambda cwd: 0)
    assert dashboard.open_pr.open_pr("wt") == "https://github.com/me/shop/pull/1"
    assert dashboard.open_pr.waiting("wt") is False and dashboard.json.loads(marker.read_text())["commit"] == "abc"


def test_page_asks_no_other_site_for_anything():
    assert not re.search(r"(?:src|href)=\"https?:|url\(|@import", dashboard.PAGE)


def test_answers_are_compressed_for_a_browser_that_can_unpack_them(monkeypatch):
    monkeypatch.setattr(dashboard, "state", lambda: {"tasks": ["x" * 5000]})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
    monkeypatch.setattr(dashboard, "PORT", server.server_port)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(headers):
        c = http.client.HTTPConnection("127.0.0.1", server.server_port)
        c.request("GET", "/api/state", headers=headers)
        r = c.getresponse()
        return r.getheader("Content-Encoding"), r.read()

    try:
        kind, body = get({"Accept-Encoding": "gzip, deflate"})
        assert kind == "gzip" and len(body) < 500 and json.loads(gzip.decompress(body))["tasks"] == ["x" * 5000]
        assert get({}) == (None, json.dumps({"tasks": ["x" * 5000]}).encode())
    finally:
        server.shutdown()


def watcher_board(tmp_path, monkeypatch, running):
    """A board with nothing real in it, and a fake look at the watcher's lock that answers `running`."""
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(dashboard.config, "load", lambda: {"repos": {}, "warnings": [], "task_types": {}})
    monkeypatch.setattr(dashboard.config, "settings_rows", lambda: [])
    monkeypatch.setattr(dashboard.mcp_tools, "view", lambda *a: [])
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a: {})
    dashboard._WATCH[:] = [0.0, False]             # start each reading from a fresh look
    monkeypatch.setattr(dashboard, "look_watcher", lambda: running)


def test_state_carries_whether_the_watcher_runs(tmp_path, monkeypatch):
    watcher_board(tmp_path, monkeypatch, True)
    assert dashboard.read_state(24)["watcher"] is True
    watcher_board(tmp_path, monkeypatch, False)
    assert dashboard.read_state(24)["watcher"] is False


def test_one_look_at_the_lock_serves_the_page_and_the_notifier(monkeypatch):
    calls = []
    dashboard._WATCH[:] = [0.0, False]
    monkeypatch.setattr(dashboard, "look_watcher", lambda: calls.append(1) or True)
    assert dashboard.watcher_status() is True
    assert dashboard.watcher_status() is True      # the same answer, without a second look
    assert dashboard.watcher_running() is True     # a direct look is fresh, but the state keeps the reuse
    assert len(calls) == 2                         # one look for the state, one for the direct ask


def sent_notices(monkeypatch):
    sent = []
    monkeypatch.setattr(dashboard, "notify", lambda title, text: sent.append(title))
    return sent


def test_a_watcher_that_stops_notifies_once(tmp_path, monkeypatch):
    sent, notice = sent_notices(monkeypatch), dashboard.WatcherNotice()

    def look(running):
        watcher_board(tmp_path, monkeypatch, running)
        notice.look(dashboard.state()["watcher"])

    look(True)
    look(False)                                     # a restart takes a moment: one missed look is not news
    assert sent == []
    look(False)                                     # two looks in a row find it stopped
    assert sent == ["Watcher stopped"]
    look(False)                                     # nothing more until it has run in between
    assert sent == ["Watcher stopped"]
    look(True)
    look(False)
    look(False)
    assert sent == ["Watcher stopped", "Watcher stopped"]


def test_a_watcher_already_stopped_at_the_start_is_not_news(tmp_path, monkeypatch):
    sent, notice = sent_notices(monkeypatch), dashboard.WatcherNotice()
    for running in (False, False, False):
        watcher_board(tmp_path, monkeypatch, running)
        notice.look(dashboard.state()["watcher"])
    assert sent == []


def decided_board(tmp_path, monkeypatch):
    """A watched repository `shop` with one finished task whose reviewer decided one thing and asked another."""
    board_with_sessions(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / "tasks").mkdir(parents=True)
    task = repo / "tasks" / "slug.md"
    task.write_text("---\ntitle: Short names\nallowed: src/*\nchecks: python -m pytest -q\ntier: cheap\nstatus: done\n---\nCut them.\n", encoding="utf-8")
    monkeypatch.setattr(dashboard.config, "load", lambda *a: {"repos": {"shop": {"path": str(repo), "tasks": str(repo / "tasks")}}})
    monkeypatch.setattr(dashboard, "task_paths", lambda repos: {"shop/slug": str(task)})
    monkeypatch.setattr(dashboard, "look_watcher", lambda: True)
    rid = blocked_report(tmp_path, status="ready", **{"task.md": task})
    with open(tmp_path / "logs" / f"{rid}.md", "a", encoding="utf-8") as f:
        f.write("\n## Decided for the user\n\n- DECIDED: How long may a name be? -> 200 characters, as elsewhere\n")
    return repo, task, rid


def test_what_was_decided_for_the_user_is_listed_until_they_have_seen_it(tmp_path, monkeypatch):
    _, _, rid = decided_board(tmp_path, monkeypatch)
    items = dashboard.state()["decided"]
    assert [(i["title"], i["question"], i["answer"]) for i in items] == [
        ("Short names", "How long may a name be?", "200 characters, as elsewhere"), ("Short names", "sidebar or tabs?", "")]
    blocked_report(tmp_path, "loop-demo-20261216-130000", status="ready", **{"task.md": tmp_path / "repo/tasks/slug.md"})
    assert len(dashboard.state()["decided"]) == 2                   # a later run says it again: still one line
    assert dashboard.act("seen", "loop-other-1")[0] is False
    assert dashboard.act("seen", ",".join(i["id"] for i in dashboard.state()["decided"])) == (True, "2 put away")
    data = dashboard.state()
    assert data["decided"] == [] and data["dismissed"] == 0


def test_changing_a_decision_writes_a_small_follow_up_task(tmp_path, monkeypatch):
    repo, task, _ = decided_board(tmp_path, monkeypatch)
    item = dashboard.state()["decided"][0]
    assert dashboard.act("change", item["id"], " ")[0] is False and dashboard.act("change", "x", "80")[0] is False
    ok, message = dashboard.act("change", item["id"], "80 characters\n--- and no more")
    assert ok and message == "created slug-change.md"
    made = dashboard.load_task(str(repo / "tasks" / "slug-change.md"))
    assert (made["status"], made["allowed"], made["checks"], made["after"]) == ("todo", ["src/*"], ["python -m pytest -q"], ["slug"])
    assert made["title"] == "Change: How long may a name be?"
    assert "200 characters, as elsewhere" in made["body"] and "80 characters\n--- and no more" in made["body"] and "Cut them." in made["body"]
    assert [i["question"] for i in dashboard.state()["decided"]] == ["sidebar or tabs?"]        # it is on its way
    left = dashboard.state()["decided"][0]
    assert dashboard.act("change", left["id"], "Tabs")[1] == "created slug-change-2.md"


def test_only_a_question_pops_up_at_once(monkeypatch):
    sent = []
    monkeypatch.setattr(dashboard, "notify", lambda title, text: sent.append((title, text)))
    row = lambda name, kind, **act: {"hide": name, "title": name, "act": {"kind": kind, **act}}
    ask = lambda name: row(name, "answer", questions=["Hide or delete?"])
    board = lambda asks, later: {"tasks": [], "timeline": {"questions": asks, "later": [{"cause": "", "rows": later}]}}
    popups = dashboard.Popups(board([ask("old")], [row("x", "retry")]))
    popups.look(board([ask("old")], [row("x", "retry")]), 0)
    assert sent == []                                                # what waited at the start is not news
    popups.look(board([ask("old"), ask("A")], []), 10)
    assert sent == [("A question for you", "A: Hide or delete?")]
    popups.look(board([ask("A"), ask("B"), ask("C")], [row("y", "retry")]), 20)
    assert sent[1:] == [("2 questions for you", "B, C"), ("Stopped, no hurry", "y. Look when you have time.")]
    popups.look(board([], [row("y", "retry"), row("z", "answer", questions=[]), row("plan", "plan")]), 30)
    popups.look(board([], [row("z", "answer", questions=[]), row("w", "retry")]), 1000)
    assert len(sent) == 3
    popups.look(board([], [row("z", "answer", questions=[]), row("w", "retry")]), 2000)
    assert sent[3:] == [("Stopped, no hurry", "z, w. Look when you have time.")]


@pytest.fixture
def finished(tmp_path, monkeypatch):
    """The dashboard with one finished change in the repository `shop`, and its task file."""
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "T"), monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    repo, tree, run = tmp_path / "shop", tmp_path / "tree", lambda at, *a: dashboard.subprocess.run(["git", "-C", str(at), *a], check=True, capture_output=True)
    (repo / "tasks").mkdir(parents=True), (tmp_path / "logs").mkdir()
    (repo / "a.py").write_text("a = 1\n"), run(repo, "init", "-b", "main"), run(repo, "add", "a.py"), run(repo, "commit", "-m", "Start")
    task = repo / "tasks" / "names.md"
    task.write_text("---\ntitle: Names\nallowed: a.py\nchecks: python -V\nstatus: done\n---\nDo it\n")
    run(repo, "worktree", "add", str(tree), "-b", "factory/names")
    run(repo, "config", "branch.factory/names.agentopsTask", str(task))
    (tree / "a.py").write_text("a = 2\n"), run(tree, "commit", "-am", "Names")
    dashboard.open_pr.mark_ready(str(tree), {"title": "Names", "body": "Do it", "work_item": ""}, "VERDICT: PASS")
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(dashboard.changes, "_SEEN", {})
    monkeypatch.setattr(dashboard, "look_watcher", lambda: True)
    monkeypatch.setattr(dashboard.config, "load", lambda *a, **k: {"repos": {"shop": {"path": str(repo), "tasks": str(repo / "tasks")}}})
    return repo


def test_a_finished_change_can_be_read_and_merged_from_the_page(finished):
    ok, items = dashboard.act("changes", "")
    assert ok and [(i["title"], i["into"], i["aside"]) for i in items] == [("Names", "main", False)]
    assert "worktree" not in items[0] and dashboard.act("read_change", "../x")[0] is False
    ok, got = dashboard.act("read_change", items[0]["id"])
    assert ok and got["files"][0]["path"] == "a.py" and "+a = 2" in got["files"][0]["patch"]
    assert not dashboard.act("merge_change", items[0]["id"], value="develop")[0]                # not the branch the page showed
    assert dashboard.act("merge_change", items[0]["id"], value="main") == (True, "merged into main; nothing was pushed")
    assert (finished / "a.py").read_text() == "a = 2\n" and dashboard.act("changes", "") == (True, [])


def test_asking_for_something_else_writes_a_follow_up_task(finished):
    item = dashboard.act("changes", "")[1][0]["id"]
    assert not dashboard.act("ask_change", item, "  ")[0]
    ok, message = dashboard.act("ask_change", item, "Use 3 instead")
    assert ok and message == "created names-change.md"
    task = dashboard.load_task(str(finished / "tasks" / "names-change.md"))
    assert (task["status"], task["after"], task["allowed"], task["checks"]) == ("todo", ["names"], ["a.py"], ["python -V"])
    assert "Use 3 instead" in task["body"] and "Do it" in task["body"]


def test_a_change_that_clashes_can_be_made_to_fit(finished):
    item = dashboard.act("changes", "")[1][0]["id"]
    assert dashboard.act("fit_change", item) == (False, "it fits already: merge it")
    (finished / "a.py").write_text("a = 7\n")
    subprocess.run(["git", "-C", str(finished), "commit", "-qam", "Mine"], check=True)
    assert dashboard.act("read_change", item)[1]["clashes"] == ["a.py"]
    assert dashboard.act("fit_change", item) == (True, "created names-fit.md")
    task = dashboard.load_task(str(finished / "tasks" / "names-fit.md"))
    assert (task["type"], task["base"], task["after"], task["allowed"], task["status"]) == ("join", "main", ["names"], ["a.py"], "todo")
    assert dashboard.act("fit_change", item)[0] is False                             # one is on its way already


def test_a_change_can_be_put_aside_and_taken_back(finished):
    item = dashboard.act("changes", "")[1][0]["id"]
    assert dashboard.act("aside", item)[0] and dashboard.act("changes", "")[1][0]["aside"] is True
    assert dashboard.act("aside", item)[0] and dashboard.act("changes", "")[1][0]["aside"] is False


def test_opening_the_folder_of_a_change(finished, monkeypatch):
    opened = []
    monkeypatch.setattr(dashboard.changes, "show_folder", opened.append)
    item = dashboard.act("changes", "")[1][0]["id"]
    assert dashboard.act("open_folder", item)[0] and opened[0].endswith("tree")
    assert not dashboard.act("open_folder", "C:/Windows")[0] and len(opened) == 1
