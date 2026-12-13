import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import extras  # noqa: E402
import loop  # noqa: E402
import run_worker  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(extras, "HOME", str(tmp_path / "home"))
    for path, text in (("work/.claude/skills/style/SKILL.md", "use tabs"), ("work/docs/api.md", "GET /items"),
                       ("secret.txt", "s")):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    return tmp_path / "work"


def settings(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    return config.load()


def test_each_role_has_its_own_lists(tmp_path, monkeypatch, project):
    cfg = settings(tmp_path, monkeypatch, "roles:\n  reviewer:\n    skills: [style]\n    knowledge: [docs/api.md]\n")
    assert cfg["extras"]["coder"]["skills"] == []
    text = extras.prompt_text(cfg["extras"]["reviewer"], str(project))
    assert "use tabs" in text and "GET /items" in text
    assert extras.prompt_text(cfg["extras"]["coder"], str(project)) == ""


@pytest.mark.parametrize("extra", [{"skills": ["nope"], "knowledge": []}, {"skills": [], "knowledge": ["../secret.txt"]},
                                   {"skills": [], "knowledge": ["gone.md"]}])
def test_missing_or_outside_files_are_refused(project, extra):
    with pytest.raises(ValueError):
        extras.prompt_text(extra, str(project))


def test_listed_tools_and_skills_reach_the_worker_settings(project):
    os.system(f'git -C "{project}" init -q')
    task = project / "task.md"
    task.write_text("x", encoding="utf-8")
    server = {"docs": {"type": "local", "command": ["x"]}}
    run_worker.prepare(str(project), {"path": str(task)}, None, {"skills": ["style"], "knowledge": [], "tools": server})
    cfg = json.loads((project / "opencode.json").read_text(encoding="utf-8"))
    assert cfg["mcp"] == server and cfg["permission"]["skill"] == {"*": "deny"}
    assert cfg["permission"]["bash"]["gh *"] == "deny"


@pytest.mark.parametrize("text", ["roles:\n  coder:\n    skills: style\n", "roles:\n  final:\n    tools: {a: {}}\n"])
def test_bad_lists_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError):
        settings(tmp_path, monkeypatch, text)


def test_final_review_prompt_gets_its_list(tmp_path, monkeypatch, project):
    settings(tmp_path, monkeypatch, "roles:\n  final:\n    harness: opencode\n    models: [a/b]\n"
                                    "    knowledge: [docs/api.md]\n")
    seen = []
    monkeypatch.setattr(loop, "opencode_verdict", lambda worktree, model, text: seen.append(text) or "VERDICT: PASS")
    monkeypatch.setattr(loop.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    loop.real_verdict(str(project), {"body": "b"}, None)
    assert "GET /items" in seen[0] and seen[0].startswith("You are the final reviewer")
