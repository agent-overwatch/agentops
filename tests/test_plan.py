import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import loop  # noqa: E402
import plan  # noqa: E402
from taskfile import load_task  # noqa: E402


def piece(name, kind="development", allowed=None, after=(), **more):
    coding = kind == "development"
    return {"name": name, "type": kind, "title": f"Do {name}", "allowed": allowed or ([f"src/{name}/*"] if coding else []),
            "checks": [f"test {name}"] if coding else [], "after": list(after), "instructions": "do it", **more}


def check(*tasks):
    return plan.problems({"tasks": list(tasks)}, {"investigation": ""}, ["free", "cheap", "strong"])


def test_pieces_with_files_of_their_own_can_run_side_by_side():
    assert check(piece("api"), piece("page")) == []


def test_pieces_that_share_files_must_be_one_task_or_ordered():
    a, b = piece("api"), piece("page", allowed=["src/api/routes.py"])
    assert "may change the same files" in check(a, b)[0]
    assert check(a, {**b, "after": ["api"]}) == []


@pytest.mark.parametrize("tasks, said", [
    ([], "1 to 8 tasks"),
    ([piece("a", after=["b"]), piece("b", after=["a"])], "wait for each other"),
    ([piece("a", after=["gone"])], "not in the plan"),
    ([piece("a", kind="investgation")], "unknown type"),
    ([piece("a", tier="best")], "unknown tier"),
    ([piece("../x")], "lower-case name"),
    ([piece("a"), piece("a")], "lower-case name"),
    ([{**piece("a"), "checks": []}], "needs allowed and checks"),
    ([piece("a", allowed=["src/*, tests/*"])], "no commas"),
    ([{**piece("a"), "title": "x\nstatus: todo"}], "no line breaks"),
    ([{**piece("a"), "allowed": "src/*"}], "must be a list"),
])
def test_a_plan_that_cannot_work_is_refused(tasks, said):
    assert said in " ".join(check(*tasks))


def finished(*tasks):
    p = {"summary": "export", "tasks": list(tasks)}
    assert check(*tasks) == []
    return {t["name"]: t for t in plan.complete(p)["tasks"]}


def test_one_task_gets_no_extra_steps():
    assert list(finished(piece("a"))) == ["a"]
    chain = finished(piece("a"), piece("b", after=["a"]))
    assert list(chain) == ["a", "b"] and not chain["a"]["pull_request"] and chain["b"]["pull_request"]


def test_coding_pieces_side_by_side_get_a_join_that_tests_the_whole():
    tasks = finished(piece("a"), piece("b"), piece("c", after=["b"]))
    assert tasks["join"]["after"] == ["a", "c"] and tasks["join"]["checks"] == ["test a", "test b", "test c"]
    assert [n for n, t in tasks.items() if t["pull_request"]] == ["join"]


def test_questions_side_by_side_get_one_answer_unless_something_builds_on_them():
    q = lambda name: piece(name, "investigation")
    assert finished(q("db"), q("web"))["answer"]["after"] == ["db", "web"]
    assert "answer" not in finished(q("db"), q("web"), piece("fix", after=["db", "web"]))


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "shop"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    return str(root)


def says(monkeypatch, *answers):
    seen, left = [], list(answers)
    monkeypatch.setattr(loop, "first_answer", lambda folder, names, prompt, role: seen.append(prompt) or left.pop(0))
    return seen


def test_a_plan_with_a_mistake_is_asked_for_once_more(project, monkeypatch):
    good = "Here it is:\n" + json.dumps({"summary": "s", "tasks": [piece("a"), piece("b")]})
    seen = says(monkeypatch, json.dumps({"tasks": [piece("a"), piece("b", allowed=["src/*"])]}), good)
    made = plan.make(config.load(), project, "Add an export {now}")
    assert [t["name"] for t in made["tasks"]] == ["a", "b", "join"]
    assert "Add an export {now}" in seen[0] and "may change the same files" in seen[1]
    says(monkeypatch, "no", "still no")
    with pytest.raises(ValueError, match="no usable plan"):
        plan.make(config.load(), project, "x")


def test_a_written_plan_waits_until_it_is_started(project, tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    made = plan.complete({"summary": "s", "shape": "two folders", "tasks": [
        {**piece(n), "tier": "cheap"} for n in ("api", "page")]})
    folder = plan.write(os.path.join(project, "tasks"), "export", made, "the goal", "planned")
    assert sorted(os.listdir(folder)) == ["PLAN.md", "export-api.md", "export-join.md", "export-page.md"]
    join = load_task(os.path.join(folder, "export-join.md"))
    assert join["type"] == "join" and join["after"] == ["export-api", "export-page"] and join["pull_request"]
    assert not load_task(os.path.join(folder, "export-api.md"))["pull_request"]
    repos = {"shop": {"path": project, "tasks": os.path.join(project, "tasks")}}
    started = []

    def spawn(cmd, env):
        started.append(os.path.basename(cmd[cmd.index("--task") + 1]))
        return type("P", (), {"pid": 1, "poll": lambda self: None})()

    loop.watch_once(repos, {}, 5, spawn)
    assert started == []
    assert plan.start(folder) == 3 and plan.start(folder) == 0
    loop.watch_once(repos, {}, 5, spawn)
    assert started == ["export-api.md", "export-page.md"]        # the join waits for both
    with pytest.raises(ValueError, match="already exists"):
        plan.write(os.path.join(project, "tasks"), "export", made, "g", "planned")
