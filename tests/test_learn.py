import json
import os
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashboard  # noqa: E402
import extras  # noqa: E402
import learn  # noqa: E402
from adapters import claude_code  # noqa: E402


def project(tmp_path, monkeypatch, *said):
    repo = tmp_path / "shop"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for number, text in enumerate(said, 1):
        path = tmp_path / "claude" / "p" / f"session-{number:08d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        events = [{"type": "user", "cwd": str(repo), "timestamp": "2026-01-01T00:00:00Z", "message": {"content": text}},
                  {"type": "assistant", "cwd": str(repo), "message": {"model": "m", "content": [], "usage": {}}}]
        path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    monkeypatch.setattr(claude_code, "CLAUDE", str(tmp_path / "claude"))
    monkeypatch.setattr(claude_code, "TAILS", {})
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    return str(repo)


def answer(*items):
    return lambda prompt: "Here:\n" + json.dumps(list(items))


RULE = {"kind": "rule", "title": "Money in cents", "text": "Store money as whole cents.",
        "evidence": ["00000001", "00000002"]}


def test_only_suggestions_backed_by_two_real_sessions_are_kept(tmp_path, monkeypatch):
    repo = project(tmp_path, monkeypatch, "use cents", "no floats for money")
    once = dict(RULE, title="once", evidence=["00000001", "made-up"])
    message, new = learn.learn(repo, 24, answer(RULE, once, {"kind": "settings", "title": "x", "text": "y"}))
    assert [s["title"] for s in new] == ["Money in cents"], message
    assert learn.learn(repo, 24, answer(RULE))[1] == []        # not suggested twice


def test_nothing_reaches_workers_until_accepted(tmp_path, monkeypatch):
    repo = project(tmp_path, monkeypatch, "a", "b")
    learn.learn(repo, 24, answer(RULE))
    none = {"skills": [], "knowledge": []}
    assert extras.prompt_text(none, repo) == ""
    assert learn.decide(repo, 1, True) == "added to the project's lessons"
    assert "Store money as whole cents." in extras.prompt_text(none, repo)
    assert learn.decide(repo, 1, True) == "no suggestion 1 is waiting"


def test_secrets_are_not_sent_and_other_projects_are_left_out(tmp_path, monkeypatch):
    repo = project(tmp_path, monkeypatch, "password = 'hunter2hunter2'", "fine")
    text, known = learn.digest(repo, 24)
    assert "hunter2" not in text and "fine" in text and len(known) == 2
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    assert learn.digest(str(other), 24)[1] == set()


def test_worktrees_share_their_projects_lessons(tmp_path, monkeypatch):
    repo = project(tmp_path, monkeypatch)
    git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True)
    git("commit", "-q", "--allow-empty", "-m", "i")
    git("worktree", "add", "-q", str(tmp_path / "wt"), "-b", "x")
    assert extras.project_key(str(tmp_path / "wt")) == extras.project_key(repo)


def test_brackets_around_the_answer_do_not_lose_it():
    answer_text = "See [1].\n" + json.dumps([RULE]) + "\nDone [see above]."
    assert len(learn.suggestions(answer_text, {"00000001", "00000002"})) == 1


def test_a_broken_opencode_database_is_left_out(tmp_path, monkeypatch):
    repo = project(tmp_path, monkeypatch, "a", "b")
    monkeypatch.setattr(learn.opencode, "sessions", lambda *a: (_ for _ in ()).throw(sqlite3.DatabaseError("locked")))
    assert len(learn.digest(repo, 24)[1]) == 2


def test_workers_may_not_touch_the_lessons():
    with open(os.path.join(os.path.dirname(learn.__file__), "templates", "opencode.json"), encoding="utf-8") as f:
        assert json.load(f)["permission"]["bash"]["*.agentops/learning*"] == "deny"


def test_the_learner_run_is_logged_as_learning(tmp_path, monkeypatch):
    monkeypatch.setattr(learn.config, "load", lambda: {"learner": "p/m"})
    monkeypatch.setattr(learn.loop, "opencode_verdict", lambda *a: "ok")
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    assert learn.ask_model("prompt") == "ok"
    [log] = (tmp_path / "logs").glob("learn-*.jsonl")
    lines = log.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    assert first["kind"] == "learning" and first["model"] == "p/m" and first["answer"] is True
    assert json.loads(lines[-1])["status"] == "done"
