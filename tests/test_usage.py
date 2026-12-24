"""Usage records and the list-price table: prices from the two files, one line per call, dashboard grouping."""
import json
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import loop  # noqa: E402
import run_worker  # noqa: E402
import usage  # noqa: E402
from adapters import claude_code  # noqa: E402


def test_price_reads_both_price_files_and_aliases():
    assert usage.price("claude-opus-5-5", {"input": 1_000_000, "output": 1_000_000}) == pytest.approx(24.0)
    assert usage.price("claude-sonnet-5-5", {"input": 1_000_000, "output": 1_000_000,
                                             "cache_read": 1_000_000, "cache_write": 1_000_000}) == \
        pytest.approx(2 + 10 + .1 + 2.5)
    assert usage.price("opus", {"input": 1_000_000}) == pytest.approx(4.0)
    assert usage.price("anthropic/claude-opus-5-5-20260101", {"input": 1_000_000}) == pytest.approx(4.0)
    assert usage.price("openrouter/deepseek/deepseek-v4.1-flash-1017", {"input": 1_000_000,
                                                                       "output": 1_000_000}) == pytest.approx(.22)
    assert usage.price("some-model-nobody-priced", {"input": 1}) is None


def test_record_writes_one_line_with_the_session_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "PATH", str(tmp_path / "logs" / "usage.jsonl"))
    monkeypatch.setenv("AGENTOPS_SESSION_ID", "session-1")
    usage.record("coder", "m", "opencode", input=5, output=6, cache_read=7, cache_write=8, reported_cost=0.5)
    [row] = usage.read()
    assert row["session"] == "session-1" and row["reported_cost"] == 0.5
    assert (row["input"], row["output"], row["cache_read"], row["cache_write"]) == (5, 6, 7, 8)


def test_record_never_raises_on_a_write_error(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(usage, "PATH", str(blocker / "usage.jsonl"))     # its parent is a file
    usage.record("coder", "m", "opencode", input=1)
    assert "usage:" in capsys.readouterr().err


class FakeProc:
    returncode = 0

    def __init__(self, lines):
        self.stdout = iter(lines)
        self.stderr = []

    def poll(self):
        return 0


def test_run_model_sums_cache_tokens_and_records_them(tmp_path, monkeypatch):
    (tmp_path / ".agentops").mkdir()
    events = [{"type": "step-finish", "part": {"type": "step-finish", "cost": .25,
                                                "tokens": {"input": 5, "output": 6, "cache": {"read": 7, "write": 8}}}},
              {"type": "tool", "part": {"type": "tool", "tool": "read"}}]
    monkeypatch.setattr(run_worker.subprocess, "Popen", lambda *a, **k: FakeProc([json.dumps(e) for e in events]))
    status, stats = run_worker.run_model("openrouter/m", str(tmp_path), "prompt", str(tmp_path / "log.jsonl"),
                                         10, 10, {})
    assert (status, stats["cache_read"], stats["cache_write"]) == ("done", 7, 8)
    seen = []
    monkeypatch.setattr(run_worker.usage, "record", lambda *a, **k: seen.append((a, k)))
    run_worker.record_usage("coder", "openrouter/m", stats, "task.md", "log.jsonl")
    args, fields = seen[0]
    assert args == ("coder", "openrouter/m", "opencode")
    assert (fields["cache_read"], fields["cache_write"], fields["reported_cost"]) == (7, 8, .25)


def test_real_verdict_reads_text_and_usage_from_json(tmp_path, monkeypatch):
    (tmp_path / ".agentops").mkdir()
    seen, commands = [], []
    monkeypatch.setattr(loop.usage, "record", lambda *a, **k: seen.append((a, k)))

    def fake_run(cmd, **kw):
        commands.append(cmd)
        if cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        reply = {"result": "VERDICT: PASS\nfine", "usage": {"input_tokens": 11, "output_tokens": 12,
                                                           "cache_read_input_tokens": 13,
                                                           "cache_creation_input_tokens": 14}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(reply), "")

    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    assert loop.real_verdict(str(tmp_path), {"body": "x", "path": "task.md"}, "opus") == "VERDICT: PASS\nfine"
    assert "--output-format" in commands[-1] and "json" in commands[-1]
    args, fields = seen[0]
    assert args == ("final", "opus", "claude-code")
    assert fields == {"input": 11, "output": 12, "cache_read": 13, "cache_write": 14, "task": "task.md"}


def test_claude_code_adapter_keeps_the_four_token_kinds_apart(tmp_path):
    path = tmp_path / "s.jsonl"
    event = {"type": "assistant", "timestamp": "2026-01-01T00:00:00Z",
             "message": {"id": "m1", "model": "claude-x", "content": [],
                         "usage": {"input_tokens": 5, "output_tokens": 6,
                                   "cache_read_input_tokens": 7, "cache_creation_input_tokens": 8}}}
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    t = claude_code.tail(str(path))
    assert (t["in"]["m1"], t["out"]["m1"], t["cache_read"]["m1"], t["cache_write"]["m1"]) == (5, 6, 7, 8)
    assert t["when"]["m1"] == 1767225600.0            # 2026-01-01T00:00:00Z, dated at the message
    [entry] = claude_code.usage_entries(t, "s", "planner")
    assert entry["ts"] == 1767225600.0 and entry["tokens"] == {"input": 5, "output": 6,
                                                              "cache_read": 7, "cache_write": 8}


def test_planner_usage_keeps_each_messages_own_day():
    now = time.time()
    old = now - 10 * 86400
    task = {"last": now, "harness": "Claude Code", "usage": [
        {"role": "planner", "model": "m", "session": "s", "ts": old, "tokens": {"input": 1}},
        {"role": "planner", "model": "m", "session": "s", "ts": now, "tokens": {"input": 2}}]}
    records = usage.planner([task])
    assert [r["ts"] for r in records] == [old, now]
    assert [r["input"] for r in usage.within(records, 1)] == [2]     # the older message is not counted as today


def test_price_survives_a_missing_or_broken_price_file(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "PRICES", str(tmp_path / "prices.json"))
    monkeypatch.setattr(usage, "MODELS", str(tmp_path / "models.json"))
    monkeypatch.setattr(usage, "_TABLES", {})
    assert usage.price("claude-opus-5-5", {"input": 1}) is None            # nothing to read yet
    (tmp_path / "prices.json").write_text("{ not json", encoding="utf-8")  # a typo by hand, as the README invites
    (tmp_path / "models.json").write_text('{"prices": {"openrouter/m": [1, 2]}}', encoding="utf-8")
    assert usage.price("some-unknown-model", {"input": 1}) is None
    assert usage.price("openrouter/m", {"input": 1_000_000}) == pytest.approx(1.0)


def _hermetic_dashboard(monkeypatch, sessions=None):
    """No real OpenCode database, settings or task files leak into the panel under test."""
    monkeypatch.setattr(dashboard.claude_code, "sessions", sessions or (lambda hours, now: {}))
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a, **k: {})
    monkeypatch.setattr(dashboard.config, "load", lambda: {})
    monkeypatch.setattr(dashboard, "taskfiles", lambda repos: [])
    monkeypatch.setattr(dashboard, "blocked_tasks", lambda: [])


def test_dashboard_groups_usage_by_role_and_model_over_the_period(tmp_path, monkeypatch):
    _hermetic_dashboard(monkeypatch)
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    now = time.time()
    lines = [
        {"ts": now, "role": "coder", "model": "openrouter/deepseek/deepseek-v4.1-flash-1017",
         "harness": "opencode", "input": 1_000_000, "output": 1_000_000, "reported_cost": .22, "session": "s1"},
        {"ts": now, "role": "final", "model": "claude-opus-5-5", "harness": "claude-code",
         "input": 1_000_000, "session": "s1"},
        {"ts": now, "role": "coder", "model": "unpriced", "harness": "opencode", "input": 10, "session": "s1"},
        {"ts": now - 10 * 86400, "role": "coder", "model": "claude-opus-5-5", "harness": "claude-code",
         "input": 1_000_000},
    ]
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "usage.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines) + '{"half a line\n',
                                      encoding="utf-8")
    panels = dashboard.state()["usage"]
    today = {(r["role"], r["model"]): r for r in panels["today"]["rows"]}
    assert len(today) == 3 and panels["today"]["total"]["calls"] == 3
    paid = today[("coder", "openrouter/deepseek/deepseek-v4.1-flash-1017")]
    assert paid["paid_label"].startswith("$0.2200") and paid["list_label"].startswith("$0.2200")
    plan = today[("final", "claude-opus-5-5")]
    assert plan["paid_label"] == "plan" and plan["list_label"].startswith("$4.0000 (what the API would charge")
    assert today[("coder", "unpriced")]["list_label"] == "no price"
    assert panels["30"]["total"]["calls"] == 4 and panels["7"]["total"]["calls"] == 3


def test_usage_panels_read_planner_sessions_over_the_whole_period(tmp_path, monkeypatch):
    def planner_task(session, last):
        return {"last": last, "harness": "Claude Code",
                "usage": [{"role": "planner", "model": "claude-opus-5-5", "session": session,
                           "tokens": {"input": 1_000_000}}]}

    def sessions(hours, now):
        if hours < 30 * 24:                 # the board's 24-hour read: no board rows in this test
            return {}
        return {"today": planner_task("today", now),            # the panel read must reach both
                "old": planner_task("old", now - 10 * 86400)}

    _hermetic_dashboard(monkeypatch, sessions)
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    (tmp_path / "logs").mkdir()
    panels = dashboard.state()["usage"]
    assert panels["today"]["total"]["calls"] == 1        # the 10-day-old session is not counted as today
    assert panels["7"]["total"]["calls"] == 1
    assert panels["30"]["total"]["calls"] == 2           # and it is not lost by a 24-hour read


def test_dashboard_still_works_with_a_broken_price_file(tmp_path, monkeypatch):
    _hermetic_dashboard(monkeypatch)
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(usage, "PRICES", str(tmp_path / "prices.json"))
    monkeypatch.setattr(usage, "MODELS", str(tmp_path / "models.json"))
    monkeypatch.setattr(usage, "_TABLES", {})
    (tmp_path / "prices.json").write_text("{ not json", encoding="utf-8")
    (tmp_path / "models.json").write_text("{}", encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "usage.jsonl").write_text(json.dumps(
        {"ts": time.time(), "role": "final", "model": "claude-opus-5-5", "harness": "claude-code",
         "input": 1_000_000, "session": "s1"}) + "\n", encoding="utf-8")
    panels = dashboard.state()["usage"]        # a broken price file must not blank the board
    assert panels["today"]["rows"][0]["list_label"] == "no price"
