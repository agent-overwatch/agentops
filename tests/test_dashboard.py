"""The dashboard reads two log formats it doesn't control; these fail when the parsing drifts."""
import http.client
import http.server
import json
import os
import subprocess
import sys
import threading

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
        assert post({"X-Token": dashboard.TOKEN, "Host": host}) == 200 and called == [("stop", "x")]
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
    assert [t["id"] for t in tasks] == ["s1", ""]
    assert sorted((a["title"], a["role"]) for a in tasks[0]["agents"]) == [("Bug review", "Reviews"),
                                                                        ("in-s1", "Coding"), ("paid", "Coding")]
    assert [t["handovers"] for t in tasks] == [[], []]
    assert [a["returned"] for a in tasks[0]["agents"] if a["title"] == "Bug review"] == ["found 2"]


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
