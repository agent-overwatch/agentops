"""The OpenCode adapter reads a database it doesn't control; these fail when the reading drifts."""
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import hosts  # noqa: E402
from adapters import claude_code, common, opencode  # noqa: E402


def database(path, parts, finish="stop"):
    db = sqlite3.connect(path)
    db.executescript("create table session(id, parent_id, title, directory, time_created, time_updated);"
                     "create table message(id, session_id, time_created, time_updated, data);"
                     "create table part(id, message_id, session_id, time_created, time_updated, data);")
    now = int(time.time() * 1000)
    db.execute("insert into session values('ses_1', null, 'Fix it', 'C:/w/shop', ?, ?)", (now, now))
    db.execute("insert into session values('ses_worker', null, 'w', 'C:/w/shop', ?, ?)", (now, now))
    for mid, data in (("m1", {"role": "user"}),
                      ("m2", {"role": "assistant", "providerID": "github-copilot", "modelID": "gpt-6.2-sol",
                              "tokens": {"output": 5, "input": 2}, "finish": finish})):
        db.execute("insert into message values(?, 'ses_1', ?, ?, ?)", (mid, now, now, json.dumps(data)))
    for i, (mid, data) in enumerate(parts):
        db.execute("insert into part values(?, ?, 'ses_1', ?, ?, ?)", (f"p{i}", mid, now + i, now + i, json.dumps(data)))
    db.commit()
    db.close()


def tool(name, status="completed", output="", **inp):
    return ("m2", {"type": "tool", "tool": name, "state": {"status": status, "input": inp, "output": output}})


def board(tmp_path, monkeypatch, parts, **more):
    database(str(tmp_path / "oc.db"), parts, **more)
    monkeypatch.setattr(opencode, "DB", str(tmp_path / "oc.db"))
    monkeypatch.setattr(opencode, "WAITING", str(tmp_path / "waiting.jsonl"))
    monkeypatch.setattr(opencode, "CACHE", {})
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "none"))
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(common, "repo_of", lambda cwd: hosts.parse("https://github.com/me/shop"))
    os.makedirs(tmp_path / "logs", exist_ok=True)
    (tmp_path / "logs" / "w-20260101-000000.jsonl").write_text(json.dumps({"sessionID": "ses_worker"}) + "\n")


def test_opencode_session_reaches_the_board(tmp_path, monkeypatch):
    board(tmp_path, monkeypatch, [
        ("m1", {"type": "text", "text": "do issue #3"}),
        tool("edit", filePath="C:/w/shop/a.py"),
        tool("bash", command="gh pr create", output="https://github.com/me/shop/pull/4\n"),
        ("m2", {"type": "text", "text": "Done.\n\nShould I merge it?"})])
    [task] = dashboard.state()["tasks"]        # the worker's own session is left out
    assert (task["title"], task["harness"], task["model"]) == ("Fix it", "OpenCode", "github-copilot/gpt-6.2-sol")
    assert task["prs"] == [{"url": "https://github.com/me/shop/pull/4", "label": "shop#4"}]
    assert task["issue"]["label"] == "shop#3" and task["coded"]
    assert task["urgent"] and task["you"] == "Answer: Should I merge it?"
    assert dashboard.agent_log("ses_1")[-1].startswith("says: Done.")


def test_opencode_permission_request_needs_you(tmp_path, monkeypatch):
    board(tmp_path, monkeypatch, [tool("bash", "running", command="rm x")], finish=None)
    assert not dashboard.state()["tasks"][0]["urgent"]
    (tmp_path / "waiting.jsonl").write_text('{"session": "ses_1", "waiting": true}\n')
    assert dashboard.state()["tasks"][0]["you"] == "Answer the question waiting in OpenCode"
