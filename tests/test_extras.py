import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import dashboard  # noqa: E402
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
    monkeypatch.setattr(loop, "opencode_verdict", lambda worktree, model, text, log=None: seen.append(text) or "VERDICT: PASS")
    monkeypatch.setattr(loop.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    loop.real_verdict(str(project), {"body": "b", "skills": [], "knowledge": [], "knowledge_bases": []}, None)
    assert "GET /items" in seen[0] and seen[0].startswith("You are the final reviewer")


def test_knowledge_base_gives_the_index_and_a_copy_of_the_documents(tmp_path, project):
    base = tmp_path / "payments"
    for path, text in (("index.md", "- refunds: rules/refunds.md"), ("rules/refunds.md", "30 days"),
                       (".env", "KEY=x"), ("tool.exe", "x")):
        (base / path).parent.mkdir(parents=True, exist_ok=True)
        (base / path).write_text(text, encoding="utf-8")
    text = extras.prompt_text({"skills": [], "knowledge": [], "knowledge_bases": [str(base / "index.md")]}, str(project))
    copy = project / ".agentops" / "kb" / "1-payments"
    assert "refunds: rules/refunds.md" in text and "30 days" not in text
    assert (copy / "rules" / "refunds.md").read_text(encoding="utf-8") == "30 days"
    assert not (copy / ".env").exists() and not (copy / "tool.exe").exists()
    extras.prompt_text({"skills": [], "knowledge": [], "knowledge_bases": []}, str(project))
    assert not copy.exists()


def test_knowledge_base_needs_a_full_path(project):
    with pytest.raises(ValueError):
        extras.prompt_text({"skills": [], "knowledge": [], "knowledge_bases": ["docs/api.md"]}, str(project))


ROLE = {"skills": ["style"], "knowledge": [], "knowledge_bases": [], "tools": {}}


def test_task_adds_to_its_role():
    merged = extras.combine(ROLE, {"skills": ["ponytail", "api"], "knowledge_bases": ["billing"]},
                            {"billing": "C:/k/billing/index.md"})
    assert merged["skills"] == ["style", "api"] and merged["knowledge_bases"] == ["C:/k/billing/index.md"]
    assert extras.given(merged) == ["knowledge base billing"]


@pytest.mark.parametrize("chosen", [{"skills": ["../x"]}, {"skills": ["C:/x"]}, {"knowledge": [os.path.abspath("x.md")]},
                                    {"knowledge_bases": ["C:/k/index.md"]}])
def test_a_task_cannot_reach_outside(chosen):
    with pytest.raises(ValueError):
        extras.combine(ROLE, chosen, {})


def test_dashboard_reports_the_documents_opened(tmp_path):
    log = tmp_path / "t-20260101-000000.jsonl"
    events = [{"type": "agentops_start", "model": "a/b", "at": "2026-01-01T00:00:00", "given": ["knowledge base billing"]}]
    for tool, key, value in (("read", "filePath", "C:\\w\\.agentops\\kb\\1-billing\\rules\\refunds.md"),
                             ("bash", "command", "cat .agentops/kb/1-billing/rules/refunds.md"),
                             ("glob", "pattern", ".agentops/kb/1-billing/other.md")):
        events.append({"part": {"type": "tool", "tool": tool, "state": {"input": {key: value}}}})
    log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    run = dashboard.parse(str(log))
    assert run["opened"] == ["billing/rules/refunds.md"] and run["given"] == ["knowledge base billing"]
