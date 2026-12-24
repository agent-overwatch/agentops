"""Task files: the header status fields, set_status, and the session id lookup."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import taskfile  # noqa: E402

FIELDS = """---
title: Demo
allowed: a.py
status: todo
base: dev
after: one, two
from: s1
result: C:/logs/loop-demo.md
reason: why
pid: 123
---
Body line 1.
Body line 2.
"""


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def test_new_header_fields_are_read(tmp_path):
    task = taskfile.load_task(str(write(tmp_path, "t.md", FIELDS)))
    assert (task["status"], task["base"], task["from"]) == ("todo", "dev", "s1")
    assert task["after"] == ["one", "two"]
    assert (task["result"], task["reason"], task["pid"]) == ("C:/logs/loop-demo.md", "why", "123")


def test_missing_fields_default_to_empty(tmp_path):
    task = taskfile.load_task(str(write(tmp_path, "t.md", "---\ntitle: Demo\n---\nbody\n")))
    assert (task["status"], task["base"], task["from"], task["result"], task["reason"], task["pid"]) == \
        ("", "", "", "", "", "")
    assert task["after"] == []


def test_set_status_changes_only_the_named_lines(tmp_path):
    path = write(tmp_path, "t.md", FIELDS)
    taskfile.set_status(str(path), "running", pid=456, reason=None)
    text = path.read_text(encoding="utf-8", newline="")
    assert "status: running\n" in text and "pid: 456\n" in text
    assert "reason: why" not in text
    assert "title: Demo\n" in text and "allowed: a.py\n" in text and "from: s1\n" in text
    assert text.endswith("---\nBody line 1.\nBody line 2.\n")
    assert list(tmp_path.glob(".task-*")) == []


def test_set_status_flattens_newlines_and_caps_the_value(tmp_path):
    path = write(tmp_path, "t.md", FIELDS)
    taskfile.set_status(str(path), "blocked", reason="first\nsecond")
    assert "reason: first second\n" in path.read_text(encoding="utf-8")
    taskfile.set_status(str(path), "blocked", reason="x" * 400)
    assert f"reason: {'x' * 300}\n" in path.read_text(encoding="utf-8")


def test_set_status_keeps_windows_line_endings(tmp_path):
    path = write(tmp_path, "t.md", "---\r\ntitle: Demo\r\nstatus: todo\r\n---\r\nBody\r\n")
    taskfile.set_status(str(path), "running")
    assert path.read_bytes() == b"---\r\ntitle: Demo\r\nstatus: running\r\n---\r\nBody\r\n"


def test_session_id_uses_the_first_variable_that_is_set(monkeypatch):
    for name in ("AGENTOPS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    assert taskfile.session_id() is None
    monkeypatch.setenv("OPENCODE_SESSION_ID", "opencode-1")
    assert taskfile.session_id() == "opencode-1"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "")
    assert taskfile.session_id() == "opencode-1"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-1")
    assert taskfile.session_id() == "claude-1"
    monkeypatch.setenv("AGENTOPS_SESSION_ID", "agentops-1")
    assert taskfile.session_id() == "agentops-1"
