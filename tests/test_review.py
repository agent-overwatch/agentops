"""The intermediate review: a reviewer that can only read, and an answer that has to be a review."""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import config  # noqa: E402
import harness  # noqa: E402
import run_worker  # noqa: E402

FOUND = "## In plain words\n\n- Totals are wrong on an empty cart.\n\n## Details\n\n1. app.py:3 divides by zero."
POPEN = subprocess.Popen


@pytest.fixture
def review(tmp_path, monkeypatch):
    """review({model: (its answer, exit code)}) -> (exit code of the run, the review or None, what was started)"""
    home = tmp_path / "agentops"
    shutil.copytree(os.path.join(ROOT, "templates"), home / "templates")
    monkeypatch.setattr(run_worker, "HERE", str(home))
    worktree = tmp_path / "w"
    (worktree / ".agentops").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    (worktree / "app.py").write_text("x = 1\n", encoding="utf-8")
    settings = tmp_path / "c.yaml"
    monkeypatch.setattr(config, "PATH", str(settings))
    monkeypatch.setattr(run_worker, "MODELS", run_worker.MODELS)        # main() replaces it
    monkeypatch.setattr(harness.shutil, "which", lambda name: name)
    started = []

    def run(answers, extra=""):
        def popen(cmd, *a, **kw):
            if cmd[0] not in ("opencode", "claude", "codex"):
                return POPEN(cmd, *a, **kw)
            started.append(cmd)
            text, code = answers[next(m for m in answers if m.split(":")[-1] in cmd)]
            events = [{"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"input": {}}}},
                      {"type": "text", "part": {"type": "text", "text": text}},
                      {"type": "step_finish", "part": {"type": "step-finish", "cost": 0, "tokens": {}}}]
            if cmd[0] == "claude":
                events = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}},
                          {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
                          {"type": "result", "usage": {}}]
            script = f"import sys\nprint({chr(10).join(map(json.dumps, events))!r})\nsys.exit({code})"
            return POPEN([sys.executable, "-c", script], *a, **{**kw, "shell": False})

        monkeypatch.setattr(subprocess, "Popen", popen)
        settings.write_text(f"roles:\n  reviewer:\n    models: {json.dumps(list(answers))}\n{extra}", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["run_worker.py", "--worktree", str(worktree), "--no-ponytail", "--task",
                                          str(home / "templates" / "review.md"), "--tier", "review"])
        with pytest.raises(SystemExit) as done:
            run_worker.main()
        saved = worktree / ".agentops" / "REVIEW.md"
        return done.value.code, saved.read_text(encoding="utf-8") if saved.exists() else None, started

    run.worktree, run.home = worktree, home
    return run


def test_the_reviewer_may_only_read(review):
    code, said, started = review({"openrouter/a": (FOUND, 0)}, "    tools: {docs: {type: local, command: [x]}}\n")
    assert (code, said) == (0, FOUND)
    rules = json.loads((review.worktree / "opencode.json").read_text(encoding="utf-8"))["permission"]
    assert next(iter(rules)) == "*" and rules["*"] == "deny" and "--auto" not in started[0]
    assert {k for k, v in rules.items() if v == "allow"} == {"glob", "grep", "list", "docs_*"}
    assert rules["read"]["*.env"] == "deny"
    prompt = (review.worktree / ".agentops" / "prompt.md").read_text(encoding="utf-8")
    assert "coding worker" not in prompt and "use your tools to edit files" not in prompt


def test_claude_reviews_with_reading_tools_only(review):
    code, said, started = review({"claude-code:haiku": (FOUND, 0)})
    assert (code, said) == (0, FOUND)
    assert started[0][started[0].index("--tools") + 1] == harness.READ_TOOLS and "--allowedTools" not in started[0]


@pytest.mark.parametrize("answer", [("", 0), ("I will now look at the diff.", 0), (FOUND, 1)], ids=["empty", "no review", "crashed"])
def test_what_is_no_review_is_not_taken_for_one(review, answer):
    (review.worktree / ".agentops" / "REVIEW.md").write_text("NO FINDINGS", encoding="utf-8")       # of an earlier round
    code, said, _ = review({"openrouter/a": answer})
    assert code == 1 and said is None


def test_the_next_model_reviews_when_the_first_gives_none(review):
    code, said, started = review({"openrouter/a": ("Sure!", 0), "openrouter/b": ("**No findings.**", 0)})
    assert (code, said, len(started)) == (0, "NO FINDINGS", 2)


@pytest.mark.parametrize("said, kept", [
    ("NO FINDINGS", "NO FINDINGS"), ("`NO FINDINGS`\n", "NO FINDINGS"), ("I read the diff.\n\nNO FINDINGS", "NO FINDINGS"),
    (FOUND, FOUND), ("1. app.py:3 breaks", "1. app.py:3 breaks"), ("- app.py:3 breaks", "- app.py:3 breaks"),
    ("1. app.py:3 breaks\n\nNO FINDINGS", "1. app.py:3 breaks\n\nNO FINDINGS"),       # says both: the problem counts
    ("I read:\n- app.py\n- the tests\n\nNO FINDINGS", "NO FINDINGS"), ("## In plain words\n\nNO FINDINGS", "NO FINDINGS"),
    ("Done.", None), ("", None), ("There may be no findings here", None)])
def test_what_counts_as_a_review(said, kept):
    assert run_worker.as_review(said) == kept


def test_the_log_ends_without_a_gate(review):
    review({"openrouter/a": ("NO FINDINGS", 0)})
    log = next((review.home / "logs").glob("review-*.jsonl"))
    kinds = [json.loads(line)["type"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert kinds[0] == "agentops_start" and kinds[-1] == "agentops_end"


def test_a_worker_run_leaves_no_secret_in_its_log_or_result(review):
    key = "sk-" + "a1" * 15
    code, said, _ = review({"openrouter/a": (f"1. app.py:3 holds {key}", 0)})
    assert code == 0 and "looks like an API key" in said
    files = list((review.home / "logs").iterdir())
    assert len(files) == 2 and not [f.name for f in files if key in f.read_text(encoding="utf-8")]
