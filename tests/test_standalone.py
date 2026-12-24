import json
import dashboard


def test_standalone_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "HERE", str(tmp_path))
    monkeypatch.setattr(dashboard.claude_code, "sessions", lambda *a: {})
    monkeypatch.setattr(dashboard.opencode, "sessions", lambda *a: {})
    logs = tmp_path / "logs"
    logs.mkdir()
    for key in ("first", "second"):
        event = dict(type="agentops_start", at="2026-12-16T04:00:00", model="test/worker",
                     tier="cheap", title="art review repairs", worktree=key)
        (logs / (key + ".jsonl")).write_text(json.dumps(event))
    tasks = dashboard.state()["tasks"]
    assert {t["id"] for t in tasks} == {"standalone-workers"}
    assert all(t["agents"][0]["state"] == "coding" for t in tasks)
    (logs / "game.pipeline.json").write_text(json.dumps(dict(title="Game", runs=["first", "second"])))
    tasks = dashboard.state()["tasks"]
    assert len(tasks) == 1 and tasks[0]["id"] == "game"
    assert len(tasks[0]["lanes"]) == 2 and tasks[0]["pipeline"]["stage"] == 1
