import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import harness  # noqa: E402
import loop  # noqa: E402
import run_worker  # noqa: E402


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(harness.shutil, "which", lambda name: name)


def test_every_command_opencode_refuses_is_refused_on_claude_too():
    cmd = harness.worker_command("claude-code", "haiku", "wt")
    denied = cmd[cmd.index("--disallowedTools") + 1:]
    assert harness.denied_commands() and all(f"Bash({p})" in denied for p in harness.denied_commands())
    assert "Bash(git push*)" in denied and "WebFetch" in denied
    assert "--strict-mcp-config" in cmd and "bypassPermissions" not in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "Bash"          # an edit is not allowed in general, only in the folder


def test_a_reader_cannot_edit_or_run_commands():
    cmd = harness.reader_command("claude-code", "opus", "wt")
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob" and "--allowedTools" not in cmd
    cmd = harness.reader_command("codex", "gpt-6.2", "wt")
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert harness.worker_command("codex", "gpt-6.2", "wt")[cmd.index("--sandbox") + 1] == "workspace-write"


def test_each_program_sees_only_its_own_key(monkeypatch):
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "CLAUDE_CODE_MESSAGING_TOKEN",
                 "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.setenv(name, "x")
    seen = {h: {k for k in harness.env(h) if k.endswith(("_KEY", "_TOKEN"))} for h in config.HARNESSES}
    assert seen == {"opencode": {"OPENROUTER_API_KEY", "OPENAI_API_KEY"}, "codex": {"OPENAI_API_KEY"},
                    "claude-code": {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"}}


CLAUDE = [{"type": "system", "subtype": "init"},
          {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}}]}},
          {"type": "assistant", "message": {"content": [{"type": "text", "text": "Changed a.py"}]}},
          {"type": "result", "is_error": False, "usage": {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 11,
                                                         "cache_creation_input_tokens": 13}}]
CODEX = [{"type": "thread.started", "thread_id": "1"},
         {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "a.py"}]}},
         {"type": "item.completed", "item": {"type": "agent_message", "text": "Changed a.py"}},
         {"type": "turn.completed", "usage": {"input_tokens": 16, "cached_input_tokens": 11, "output_tokens": 7}}]


@pytest.mark.parametrize("name, printed, written", [("claude-code", CLAUDE, 13), ("codex", CODEX, 0)])
def test_a_worker_run_reads_the_same_whatever_ran_it(tmp_path, monkeypatch, name, printed, written):
    (tmp_path / ".agentops").mkdir()
    script = "import sys, json\nassert sys.stdin.read() == 'the prompt'\n" + "".join(f"print({json.dumps(json.dumps(e))})\n" for e in printed)
    monkeypatch.setattr(harness, "worker_command", lambda *a: [sys.executable, "-c", script])
    log = tmp_path / "run.jsonl"
    status, stats = run_worker.run_model(f"{name}:m", str(tmp_path), "the prompt", str(log), 60, 60, {})
    assert (status, stats["tools"], stats["text"]) == ("done", 1, "Changed a.py"), stats
    assert (stats["input"], stats["output"], stats["cache_read"], stats["cache_write"]) == (5, 7, 11, written)
    kinds = [json.loads(line)["type"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert kinds == ["agentops_start", "tool_use", "text", "step_finish", "agentops_end"]


def test_an_error_from_the_program_fails_the_run(tmp_path, monkeypatch):
    (tmp_path / ".agentops").mkdir()
    script = "import json\nprint(json.dumps({'type': 'turn.failed', 'error': {'message': 'no quota'}}))\nraise SystemExit(1)"
    monkeypatch.setattr(harness, "worker_command", lambda *a: [sys.executable, "-c", script])
    status, stats = run_worker.run_model("codex:m", str(tmp_path), "p" * 200_000, str(tmp_path / "l"), 60, 60, {})
    assert status == "error" and stats["errors"] == ["no quota"]


def test_a_codex_answer_and_its_failure(tmp_path, monkeypatch):
    out = "".join(json.dumps(e) + "\n" for e in CODEX)
    monkeypatch.setattr(loop.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, out, ""))
    recorded = []
    monkeypatch.setattr(loop.usage, "record", lambda *a, **k: recorded.append((a, k["input"], k["cache_read"])))
    assert loop.read_model(str(tmp_path), "codex:gpt-6.2", "p", "final") == "Changed a.py"
    assert recorded == [(("final", "gpt-6.2", "codex"), 5, 11)]
    monkeypatch.setattr(loop.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "not signed in"))
    with pytest.raises(RuntimeError, match="not signed in"):
        loop.read_model(str(tmp_path), "codex:gpt-6.2", "p", "final")


def test_the_next_model_answers_when_the_first_cannot(tmp_path, monkeypatch):
    def fake(folder, name, prompt, role, task, log):
        if name == "a/b":
            raise RuntimeError("busy")
        return "VERDICT: PASS"
    monkeypatch.setattr(loop, "read_model", fake)
    assert loop.first_answer(str(tmp_path), ["a/b", "claude-code:opus"], "p", "final") == "VERDICT: PASS"


def test_a_reviewer_of_your_own_adds_to_the_review(tmp_path, monkeypatch):
    path = tmp_path / "c.yaml"
    path.write_text("roles:\n  security: {kind: review, models: ['claude-code:opus'], instructions: Look for secrets.}\n"
                    "  style: {kind: review, instructions: Look at names.}\n", encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    asked = {}

    def fake(folder, names, prompt, role, *rest):
        asked[role] = (names, prompt)
        return "1. a.py:3 holds a key" if role == "security" else "`NO FINDINGS`"
    monkeypatch.setattr(loop, "first_answer", fake)
    added = loop._own_reviews(str(tmp_path), "NO FINDINGS")
    assert "From the security reviewer" in added and "style" not in added
    assert ("NO FINDINGS" + added).strip() != "NO FINDINGS"            # so the worker is asked to fix it
    assert asked["security"][0] == ["claude-code:opus"] and "Look for secrets." in asked["security"][1]
    assert asked["style"][0] == config.load()["tiers"]["review"]


@pytest.mark.parametrize("start", [
    lambda folder: run_worker.run_model("openrouter/m", folder, "p", os.path.join(folder, "l"), 60, 60, {}),
    lambda folder: loop.read_model(folder, "openrouter/m", "p", "final"),
    lambda folder: loop.read_model(folder, "claude-code:opus", "p", "final"),
    lambda folder: loop.read_model(folder, "codex:m", "p", "final"),
    lambda folder: loop.opencode_verdict(folder, "openrouter/m", "p"),           # what ask.py and learn.py call
])
def test_no_program_starts_for_a_model_outside_the_providers(tmp_path, monkeypatch, start):
    (tmp_path / ".agentops").mkdir()
    path = tmp_path / "c.yaml"
    path.write_text("providers: [github-copilot]\nroles:\n" + "".join(
        f"  {r}: {{harness: opencode, models: [github-copilot/m]}}\n" for r in ("coder", "reviewer", "final")), encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    monkeypatch.setattr(run_worker, "MODELS", config.load())
    started = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: started.append(a))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    with pytest.raises(RuntimeError, match="allows only github-copilot"):
        start(str(tmp_path))
    assert started == []


def test_opencode_is_held_to_the_same_providers(tmp_path, monkeypatch):
    path = tmp_path / "c.yaml"
    path.write_text("providers: [github-copilot]\nroles:\n" + "".join(
        f"  {r}: {{harness: opencode, models: [github-copilot/m]}}\n" for r in ("coder", "reviewer", "final")), encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    monkeypatch.setattr(run_worker, "MODELS", config.load())
    folder = tmp_path / "w"
    (folder / ".agentops").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (tmp_path / "t.md").write_text("x", encoding="utf-8")
    run_worker.prepare(str(folder), {"path": str(tmp_path / "t.md")}, None, {"skills": [], "knowledge": [], "tools": {}})
    seen = [json.loads((folder / "opencode.json").read_text(encoding="utf-8"))]
    monkeypatch.setattr(loop.shutil, "which", lambda name: name)
    monkeypatch.setattr(loop.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
        cmd, 0, '{"type":"text","part":{"type":"text","text":"ok"}}\n', ""))
    loop.opencode_verdict(str(folder), "github-copilot/m", "q")
    seen.append(json.loads((folder / "opencode.json").read_text(encoding="utf-8")))
    assert [s["enabled_providers"] for s in seen] == [["github-copilot"]] * 2
