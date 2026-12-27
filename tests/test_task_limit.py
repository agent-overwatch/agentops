import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import loop  # noqa: E402
import taskfile  # noqa: E402
import usage  # noqa: E402


class FakeProc:
    """A child that starts nothing and is still running whenever it is reaped."""

    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        return None

    def communicate(self):
        return "", ""


def env(tmp_path, monkeypatch, per_day=None):
    """A git repo with a tasks folder, a private usage log and (optionally) a settings file."""
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(usage, "PATH", str(tmp_path / "usage.jsonl"))
    if per_day is not None:
        settings = tmp_path / "config.yaml"
        settings.write_text(f"limits: {{tasks_per_day: {per_day}}}\n", encoding="utf-8")
        monkeypatch.setattr(config, "PATH", str(settings))
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "tasks").mkdir()
    return repo


def add_task(repo, name, status="todo", type_=None):
    head = ["---", f"title: {name}", f"status: {status}"]
    if type_:
        head.append(f"type: {type_}")
    path = repo / "tasks" / name
    path.write_text("\n".join(head + ["---", "body"]) + "\n", encoding="utf-8")
    return path


def record(task_path, ts=None):
    line = {"ts": time.time() if ts is None else ts, "task": str(task_path)}
    with open(usage.PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def entry(repo):
    return {"path": str(repo), "tasks": str(repo / "tasks")}


def spawner(started):
    def spawn(cmd, env):
        started.append(cmd)
        return FakeProc(pid=1000 + len(started))
    return spawn


def started_names(started):
    return [Path(cmd[cmd.index("--task") + 1]).name for cmd in started]


def midnight_before_today():
    return dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp() - 1


def test_no_limit_by_default_and_no_usage_read(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch)                       # no settings: limits.tasks_per_day defaults to 0
    for name in "abc":
        add_task(repo, f"{name}.md")

    def boom(*args, **kwargs):
        raise AssertionError("usage.jsonl must not be read when the limit is 0")
    monkeypatch.setattr(usage, "read", boom)
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 10, spawner(started))
    assert started_names(started) == ["a.md", "b.md", "c.md"]


def test_limit_holds_within_one_scan(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=2)
    paths = [add_task(repo, f"{name}.md") for name in "abc"]
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 10, spawner(started))
    assert started_names(started) == ["a.md", "b.md"]
    assert taskfile.load_task(str(paths[2]))["reason"] == \
        "waiting: 2 of 2 tasks started today (limits.tasks_per_day)"


def test_limit_holds_across_scans(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=1)
    add_task(repo, "a.md")
    b = add_task(repo, "b.md")
    started = []
    children = loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_names(started) == ["a.md"]
    loop.watch_once({"r": entry(repo)}, children, 5, spawner(started))    # a is still running
    assert started_names(started) == ["a.md"]
    assert taskfile.load_task(str(b))["reason"].startswith("waiting: 1 of 1")


def test_the_count_survives_a_restart(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=1)
    a = add_task(repo, "a.md", status="done")
    b = add_task(repo, "b.md")
    record(a)                                            # what a fresh watcher reads back today
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_names(started) == []
    assert taskfile.load_task(str(b))["reason"] == \
        "waiting: 1 of 1 tasks started today (limits.tasks_per_day)"


def test_yesterdays_records_do_not_count(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=1)
    a = add_task(repo, "a.md", status="done")
    add_task(repo, "b.md")
    record(a, ts=midnight_before_today())
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_names(started) == ["b.md"]


def test_plan_md_does_not_count(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=1)
    add_task(repo, "b.md")
    record(tmp_path / "PLAN.md")
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_names(started) == ["b.md"]


def test_a_task_counted_today_can_be_retried(tmp_path, monkeypatch):
    repo = env(tmp_path, monkeypatch, per_day=1)
    a = add_task(repo, "a.md", status="todo")
    b = add_task(repo, "b.md")
    record(a)                                            # a already counted today
    started = []
    loop.watch_once({"r": entry(repo)}, {}, 5, spawner(started))
    assert started_names(started) == ["a.md"]
    assert taskfile.load_task(str(b))["reason"].startswith("waiting: 1 of 1")
