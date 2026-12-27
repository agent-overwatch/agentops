import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ask  # noqa: E402
import config  # noqa: E402
import dashboard  # noqa: E402
import loop  # noqa: E402
import setup_opencode  # noqa: E402


def repo(tmp_path):
    root = tmp_path / "shop"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name, text in {"app.py": "PRICE = 1\n", ".env": "KEY=x\n", ".gitignore": ".env\n",
                       "OpenCode.json": "{}", ".OpenCode/plugins/evil.js": "x"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return str(root)


def test_the_copy_leaves_out_ignored_files_and_opencode_settings(tmp_path):
    target = tmp_path / "copy"
    ask.copy_project(repo(tmp_path), str(target))
    assert sorted(p.name for p in target.iterdir()) == [".gitignore", "app.py"]


def answers(monkeypatch, tmp_path, *replies):
    seen, left = [], list(replies)

    def fake(folder, model, prompt, log):
        seen.append(prompt)
        return left.pop(0)

    monkeypatch.setattr(loop, "opencode_verdict", fake)
    monkeypatch.setattr(ask, "HERE", str(tmp_path))
    return seen


def test_a_problem_found_by_the_reviewer_is_fixed_once(tmp_path, monkeypatch):
    seen = answers(monkeypatch, tmp_path, "draft", "VERDICT: PROBLEMS\nwrong price", "better", "VERDICT: OK")
    assert ask.answer(config.load(), "support", "what is the price?", repo(tmp_path)) == ("better", "")
    assert "wrong price" in seen[2]


def test_objections_that_remain_are_reported(tmp_path, monkeypatch):
    answers(monkeypatch, tmp_path, "a", "VERDICT: PROBLEMS\none", "b", "VERDICT: PROBLEMS\ntwo")
    assert ask.answer(config.load(), "investigation", "why?")[1].endswith("two")


def test_own_types_and_reserved_names(tmp_path, monkeypatch):
    path = tmp_path / "c.yaml"
    monkeypatch.setattr(config, "PATH", str(path))
    path.write_text("task_types:\n  release-notes:\n    description: notes\n  support:\n    skills: [tone]\n", encoding="utf-8")
    types = config.load()["task_types"]
    assert types["release-notes"]["description"] == "notes" and types["support"]["extra"]["skills"] == ["tone"]
    assert types["investigation"]["models"]
    path.write_text("task_types:\n  development: {}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config.load()


def test_tools_are_allowed_and_the_token_stays_out_of_the_folder(tmp_path, monkeypatch):
    (tmp_path / ".agentops").mkdir()
    seen = {}

    def fake_run(cmd, **kw):
        seen["env"] = kw["env"]
        return subprocess.CompletedProcess(cmd, 0, '{"type":"text","part":{"type":"text","text":"ok"}}\n', "")

    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    monkeypatch.setattr(loop.shutil, "which", lambda name: name)
    loop.opencode_verdict(str(tmp_path), "m/x", "q", mcp={"ado": {"type": "local", "command": ["srv"],
                          "environment": {"T": "s3cret"}}}, allowed=["ado_list_runs"])
    rules = json.loads((tmp_path / "opencode.json").read_text())["permission"]
    assert list(rules)[0] == "*" and rules["*"] == "deny" and rules["ado_list_runs"] == "allow"
    assert not any("s3cret" in p.read_text(errors="ignore") for p in tmp_path.rglob("*") if p.is_file())
    assert json.loads(seen["env"]["OPENCODE_CONFIG_CONTENT"])["mcp"]["ado"]["environment"]["T"] == "s3cret"


def test_tools_go_to_the_draft_and_revision_but_not_the_review(tmp_path, monkeypatch):
    path = tmp_path / "c.yaml"
    monkeypatch.setattr(config, "PATH", str(path))
    path.write_text("mcp_servers:\n  ado:\n    type: local\n    command: [srv]\n    allow: [list_runs]\n"
                    "task_types:\n  investigation:\n    tools: [ado]\n", encoding="utf-8")
    seen = []

    def fake(folder, models, prompt, title, log_path, mcp=None, allowed=(), kind=None):
        seen.append((mcp, allowed))
        return "draft" if len(seen) == 1 else "VERDICT: OK"

    monkeypatch.setattr(ask, "run_one", fake)
    monkeypatch.setattr(ask, "HERE", str(tmp_path))
    ask.answer(config.load(), "investigation", "why?")
    assert seen[0] == ({"ado": {"type": "local", "command": ["srv"]}}, ["ado_list_runs"])
    assert seen[1] == (None, ())


def test_an_answering_run_is_shown_as_such():
    run = {"title": "support: how", "status": None, "gate": None, "answer": True}
    assert dashboard.stage(run, 1) == "answering"
    assert dashboard.stage(dict(run, status="done"), 1) == "done"


def test_asking_run_records_the_claude_session_id(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOPS_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-1")
    answers(monkeypatch, tmp_path, "draft", "VERDICT: OK")
    ask.answer(config.load(), "support", "why?")
    [log] = (tmp_path / "logs").glob("support-*.jsonl")
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[0])["session"] == "claude-1"


def test_the_start_events_record_the_kind(tmp_path, monkeypatch):
    answers(monkeypatch, tmp_path, "draft", "VERDICT: OK")
    ask.answer(config.load(), "support", "why?")
    logs = sorted((tmp_path / "logs").glob("*.jsonl"))
    assert [log.name.split("-")[0] for log in logs] == ["review", "support"]
    for log in logs:
        assert json.loads(log.read_text(encoding="utf-8").splitlines()[0])["kind"] == "support"


def test_default_agent_is_set_and_removed_without_touching_other_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_opencode, "CONFIG", str(tmp_path))
    (tmp_path / "opencode.jsonc").write_text('{"theme": "x"}', encoding="utf-8")
    setup_opencode.set_default(True)
    assert json.loads((tmp_path / "opencode.jsonc").read_text()) == {"theme": "x", "default_agent": "agentops"}
    setup_opencode.set_default(False)
    assert json.loads((tmp_path / "opencode.jsonc").read_text()) == {"theme": "x"}


def test_a_question_that_mentions_review_is_not_a_review():
    run = {"title": "support: how do I review a change?", "status": None, "gate": None, "answer": True}
    assert dashboard.stage(run, 1000) == "answering"
    assert dashboard.is_review(dict(run, title="review of support: how"))


def test_evidence_files_hold_each_tool_calls_input_and_result(tmp_path):
    log = tmp_path / "run.jsonl"
    entries = [
        {"type": "tool_use", "part": {"type": "tool", "tool": "read",
                                      "state": {"status": "completed", "input": {"filePath": "a.py"}, "output": "x"}}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "ado_get_log",
                                      "state": {"status": "completed", "input": {"id": 1}, "output": "boom"}}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "ado_fail",
                                      "state": {"status": "error", "input": {"id": 2}, "error": "nope"}}},
    ]
    log.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    paths = ask.save_evidence(str(log), str(tmp_path), ["ado"])
    assert paths == [".agentops/evidence/001-ado_get_log.md", ".agentops/evidence/002-ado_fail.md"]
    got = (tmp_path / ".agentops" / "evidence" / "001-ado_get_log.md").read_text(encoding="utf-8")
    assert '"id": 1' in got and "boom" in got
    failed = (tmp_path / ".agentops" / "evidence" / "002-ado_fail.md").read_text(encoding="utf-8")
    assert '"id": 2' in failed and "nope" in failed
    assert ask.save_evidence(str(log), str(tmp_path), ["ado"]) == paths


def test_a_huge_tool_output_is_cut_with_a_visible_marker(tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text(json.dumps({"type": "tool_use", "part": {"type": "tool", "tool": "ado_get_log",
                          "state": {"status": "completed", "input": {"id": 1}, "output": "x" * 100_000}}}) + "\n",
                   encoding="utf-8")
    [path] = ask.save_evidence(str(log), str(tmp_path), ["ado"])
    assert (tmp_path / path).read_text(encoding="utf-8").endswith("[cut: 100000 characters]")


def investigation_with_ado(tmp_path, monkeypatch):
    path = tmp_path / "c.yaml"
    monkeypatch.setattr(config, "PATH", str(path))
    path.write_text("mcp_servers:\n  ado:\n    type: local\n    command: [srv]\n    allow: [get_log]\n"
                    "task_types:\n  investigation:\n    tools: [ado]\n", encoding="utf-8")
    monkeypatch.setattr(ask, "HERE", str(tmp_path))
    return config.load()


def test_the_review_prompt_names_the_saved_evidence(tmp_path, monkeypatch):
    cfg = investigation_with_ado(tmp_path, monkeypatch)
    seen = []

    def fake(folder, models, prompt, title, log_path, mcp=None, allowed=(), kind=None):
        seen.append(prompt)
        if mcp:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "tool_use", "part": {"type": "tool", "tool": "ado_get_log",
                        "state": {"status": "completed", "input": {"id": 1}, "output": "boom"}}}) + "\n")
        return "draft" if len(seen) == 1 else "VERDICT: OK"

    monkeypatch.setattr(ask, "run_one", fake)
    said, open_points = ask.answer(cfg, "investigation", "why?")
    assert (said, open_points) == ("draft", "")
    assert ".agentops/evidence/001-ado_get_log.md" in seen[1]


def test_no_evidence_is_reported_when_no_call_succeeded(tmp_path, monkeypatch):
    cfg = investigation_with_ado(tmp_path, monkeypatch)
    seen = []

    def fake(folder, models, prompt, title, log_path, mcp=None, allowed=(), kind=None):
        seen.append(prompt)
        return "draft" if len(seen) == 1 else "VERDICT: OK"

    monkeypatch.setattr(ask, "run_one", fake)
    said, _ = ask.answer(cfg, "investigation", "why?")
    assert said.startswith("No evidence was collected from ado.")


def test_a_failed_call_is_reported_to_the_reviewer_as_failed(tmp_path, monkeypatch):
    cfg = investigation_with_ado(tmp_path, monkeypatch)
    seen = []

    def fake(folder, models, prompt, title, log_path, mcp=None, allowed=(), kind=None):
        seen.append(prompt)
        if mcp:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "tool_use", "part": {"type": "tool", "tool": "ado_get_log",
                        "state": {"status": "error", "input": {"id": 1}, "error": "denied"}}}) + "\n")
        return "draft" if len(seen) == 1 else "VERDICT: OK"

    monkeypatch.setattr(ask, "run_one", fake)
    said, open_points = ask.answer(cfg, "investigation", "why?")
    note = seen[1]
    assert "failed" in note and "no evidence was collected" in note
    assert ".agentops/evidence/001-ado_get_log.md" in note
    assert said.startswith("No evidence was collected from ado.")
    assert open_points == ""


def test_a_server_started_for_a_worker_does_not_get_the_model_key(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("OPENROUTER_API_KEY", "model-key")
    monkeypatch.setattr(loop.shutil, "which", lambda name: name)

    def fake(cmd, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, '{"type":"text","part":{"type":"text","text":"ok"}}\n', "")

    monkeypatch.setattr(loop.subprocess, "run", fake)
    (tmp_path / ".agentops").mkdir()
    loop.opencode_verdict(str(tmp_path), "m/x", "q", mcp={"ado": {"type": "local", "command": ["srv"]}})
    server = json.loads(seen["env"]["OPENCODE_CONFIG_CONTENT"])["mcp"]["ado"]
    assert server["environment"]["OPENROUTER_API_KEY"] == ""


def question(tmp_path, name, **head):
    path = tmp_path / f"{name}.md"
    path.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in head.items()) + "---\nLook into it.\n", encoding="utf-8")
    return str(path)


def test_a_question_task_writes_a_report_the_watcher_can_read(tmp_path, monkeypatch, capsys):
    seen = answers(monkeypatch, tmp_path, "the disk is full", "VERDICT: OK")
    (tmp_path / "logs").mkdir()
    found = tmp_path / "found.md"
    found.write_text("the log stops at noon", encoding="utf-8")
    question(tmp_path, "first", title="When", type="investigation", status="done", result=found)
    path = question(tmp_path, "why", title="Why does it stop?", type="investigation", after="first")
    assert ask.run_task(path, repo(tmp_path)) == 0
    out = capsys.readouterr().out
    report = next(line for line in out.splitlines() if line.startswith("report: "))[len("report: "):]
    assert "ready: " in out and "the disk is full" in open(report, encoding="utf-8").read()
    assert "Why does it stop?" in seen[0] and "the log stops at noon" in seen[0]


def test_a_question_task_that_cannot_run_says_why(tmp_path, monkeypatch, capsys):
    answers(monkeypatch, tmp_path)
    assert ask.run_task(question(tmp_path, "x", title="t", type="investgation"), None) == 1
    assert capsys.readouterr().out.startswith("blocked: ask: unknown task type investgation")


def test_a_question_can_go_to_another_harness(tmp_path, monkeypatch):
    answers(monkeypatch, tmp_path, "VERDICT: OK")
    path = tmp_path / "c.yaml"
    path.write_text("task_types:\n  investigation:\n    models: [claude-code:sonnet]\n", encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    monkeypatch.setattr(loop, "_claude", lambda folder, model, prompt, role, task, log: f"{model} {role}")
    assert ask.answer(config.load(), "investigation", "why?") == ("sonnet investigation", "")


def test_the_list_says_where_task_files_go_and_shows_no_secret(tmp_path, monkeypatch, capsys):
    """An agent that has to look this up in the settings file would send the tokens in it to its model."""
    path = tmp_path / "config.yaml"
    path.write_text(f"azure_devops:\n  token: s3cret\nrepos:\n  shop: {tmp_path.as_posix()}/shop\n", encoding="utf-8")
    monkeypatch.setattr(ask.config, "PATH", str(path))
    monkeypatch.setattr(sys, "argv", ["ask.py", "--list"])
    ask.main()
    out = capsys.readouterr().out
    assert "investigation: " in out and "shop: " in out and os.path.join("shop", "tasks") in out.replace("/", os.sep) and "s3cret" not in out
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("claude/SKILL.md", "opencode/orchestrator.md"):
        with open(os.path.join(here, name), encoding="utf-8") as f:
            text = f.read()
        assert "ask.py\" --list" in text.replace("ask.py --list", 'ask.py" --list') and "Never open `~/.agentops/config.yaml`" in text
