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
    assert tasks[1]["lanes"] == []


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
    monkeypatch.setattr(dashboard.config, "load", lambda: (_ for _ in ()).throw(error))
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


def test_parallel_workers_become_lanes():
    def agent(role, state, start, seconds, worktree, task="", model="m", cost=0.0, revision=False):
        return {"role": role, "state": state, "start": start, "seconds": seconds, "worktree": worktree,
                "task": task, "model": model, "cost": cost, "revision": revision}

    lanes = dashboard.lanes
    assert lanes([agent("Coding", "passed", 0, 10, "wt05", "05-floor-defenses"),
                  agent("Reviews", "done", 20, 10, "wt05", "review")]) == []
    assert lanes([agent("Coding", "passed", 0, 10, "wt05", "05-floor-defenses"),
                  agent("Coding", "passed", 1000, 10, "wt06", "06-start-menu")]) == []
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
    for name in ("export-a", "export-b"):
        (folder / f"{name}.md").write_text(f"---\ntitle: {name}\nstatus: planned\n---\nx\n", encoding="utf-8")
    ok, message = dashboard.act("start", "r/export/export-a")
    assert ok and message.startswith("2 tasks queued")
    assert [dashboard.load_task(str(folder / f"export-{x}.md"))["status"] for x in "ab"] == ["todo", "todo"]
    assert dashboard.act("start", "r/export/export-a")[0] is False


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
