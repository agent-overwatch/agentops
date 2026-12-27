"""The home screen's lines: what needs the user, what is running, and for how long. Times are minutes after noon, `now` is 100."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import timeline  # noqa: E402

NOON = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))


def at(minute):
    return NOON + minute * 60


NOW = at(100)


def run(name, start, end, worktree="wt", role="Coding", state="passed", **more):
    live = state in timeline.LIVE
    return dict({"id": name, "title": "Expire listings", "role": role, "state": state, "start": at(start),
                 "end": NOW if live else at(end), "worktree": worktree, "task_file": "", "revision": False, "events": [],
                 "report": "", "can_stop": live, "can_rerun": False, "can_pr": False, "kind": "development"}, **more)


def session(agents, sid="s1", state="done", urgent=False, **more):
    return dict({"id": sid, "title": "My session", "state": state, "urgent": urgent, "you": "Nothing", "action": None,
                 "last": at(90), "turn": at(40), "agents": agents, "events": [], "queue": None}, **more)


def taskfile(name, status, plan="", **more):
    return dict({"repo": "r", "name": name, "title": name.split("/")[-1].title(), "type": "development", "after": [],
                 "status": status, "reason": "", "mtime": at(50), "path": f"/r/{name}.md", "plan": plan}, **more)


def build(tasks=(), files=(), blocked=(), reports=(), dismissed=()):
    return timeline.build(list(tasks), list(files), list(blocked), list(reports), NOW, dismissed)


def minutes(segments):
    return [((a - NOON) / 60, (b - NOON) / 60, kind) for a, b, kind in segments]


def question(**more):
    return dict({"id": "loop-a", "title": "Expire listings", "worktree": "wt", "task": "/t.md", "when": at(60),
                 "questions": ["Hide or delete?"], "options": ["Hide", "Delete"], "message": "why"}, **more)


def test_a_question_waits_from_the_moment_the_loop_stopped():
    runs = [run("code", 10, 28), run("rev", 28, 39, role="Reviews", state="done"), run("fix", 39, 45, revision=True)]
    got = build([session(runs)], blocked=[question()],
                reports=[{"worktree": "wt", "status": "blocked", "when": at(60)}])
    [row] = got["needs"]
    assert (row["title"], row["status"], row["since"]) == ("Expire listings", "Has a question", at(60))
    assert minutes(row["segs"]) == [(10, 60, "done"), (60, 100, "wait")]
    assert row["act"] == {"kind": "answer", "id": "loop-a", "questions": ["Hide or delete?"],
                          "options": ["Hide", "Delete"], "message": "why"}
    assert [(s["name"], s["dot"]) for s in row["steps"]] == [
        ("Code", "ok"), ("Review", "bad"), ("Fix", "ok"), ("Final checks", "ok"), ("Question", "you")]
    assert got["working"] == [] and (len(got["questions"]), got["agent_count"]) == (1, 0)


def test_time_spent_waiting_earlier_stays_visible_after_the_answer():
    runs = [run("code", 10, 20), run("again", 50, 0, state="coding", revision=True)]
    got = build([session(runs)], reports=[{"worktree": "wt", "status": "blocked", "when": at(30)}])
    [row] = got["working"]
    assert minutes(row["segs"]) == [(10, 30, "done"), (30, 50, "wait"), (50, 100, "run")]
    assert row["status"] == "Fixing problems" and row["act"]["stop"] == "again"


def test_a_checked_task_waits_for_its_pull_request():
    runs = [run("code", 10, 20, can_pr=True)]
    got = build([session(runs)], reports=[{"worktree": "wt", "status": "ready", "when": at(25)}])
    [row] = got["needs"]
    assert row["status"] == "Finished and checked" and row["since"] == at(25)
    assert row["act"] == {"kind": "pr", "id": "code", "change": ""}
    assert build([session([run("code", 10, 20)])])["needs"] == []           # opened, or never marked ready


def test_one_part_of_a_plan_does_not_ask_for_its_own_pull_request():
    part = taskfile("export/a", "done", plan="export", pull_request=False)
    got = build([session([run("code", 10, 20, can_pr=True, task_file="/r/export/a.md")])], [part])
    assert got["needs"] == []


def test_agents_of_one_session_that_run_together_are_lanes_under_it():
    runs = [run("a", 50, 70, "wt1"), run("b", 50, 0, "wt2", state="coding", title="Show fees"),
            run("old", 5, 9, "wt0")]                                        # before the user's last message
    got = build([session(runs, state="working")])
    [row] = got["working"]
    assert row["title"] == "My session" and [c["title"] for c in row["children"]] == ["Expire listings", "Show fees"]
    assert minutes(row["segs"]) == [(40, 100, "run")]
    assert got["agent_count"] == 2                                          # the session itself and one worker


def test_claude_subagents_are_lanes_too():
    sub = {"id": "agent-1", "title": "Read the docs", "role": "Helpers", "state": "working", "start": at(80),
           "seconds": 1200, "events": ["read x"]}
    [row] = build([session([sub], state="working")])["working"]
    assert [(c["title"], c["status"], minutes(c["segs"])) for c in row["children"]] == [
        ("Read the docs", "Working", [(80, 100, "run")])]


def test_a_waiting_session_needs_an_answer():
    waiting = session([], urgent=True, you="Answer: Should I merge it?", state="waiting",
                      action={"text": "Should I merge it?", "links": []})
    got = build([waiting, session([], sid="s2")])
    [row] = got["needs"]
    assert row["status"] == "Has a question" and minutes(row["segs"]) == [(40, 90, "done"), (90, 100, "wait")]
    assert row["act"]["kind"] == "session" and row["act"]["text"] == "Should I merge it?"
    approve = session([], urgent=True, you="Check the Claude app: it may be waiting", state="waiting")
    assert build([approve])["needs"][0]["status"] == "May need your approval"


def test_an_idle_session_gives_its_single_task_a_line_of_its_own():
    got = build([session([run("b", 50, 0, state="coding")])])
    assert [r["title"] for r in got["working"]] == ["Expire listings"] and got["agent_count"] == 1


def test_a_plan_shows_its_tasks_side_by_side():
    files = [taskfile("export/export-a", "done", "export"), taskfile("export/export-b", "running", "export"),
             taskfile("export/export-join", "todo", "export", after=["export-a", "export-b"], title="Join both")]
    runs = [run("a", 50, 70, "wt1", task_file="/r/export/export-a.md"),
            run("b", 50, 0, "wt2", state="coding", task_file="/r/export/export-b.md")]
    got = build([session(runs)], files)
    [row] = got["working"]
    assert (row["title"], row["status"]) == ("Export", "1 of 3 tasks finished")
    assert [(c["title"], c["status"]) for c in row["children"]] == [
        ("Export-A", "Finished"), ("Export-B", "Coding"), ("Join both", "Starts when Export-B is done")]
    assert minutes(row["segs"]) == [(50, 100, "run")] and row["children"][2]["segs"] == []


def test_a_new_plan_waits_to_be_started():
    files = [taskfile("export/a", "planned", "export"), taskfile("export/b", "planned", "export", after=["a"])]
    got = build(files=files)
    [row] = got["needs"]
    assert row["status"] == "Plan ready to read" and minutes(row["segs"]) == [(50, 100, "wait")]
    assert row["act"]["kind"] == "plan" and row["act"]["id"] == "r/export/a"
    assert row["act"]["tasks"] == [{"title": "A", "note": ""}, {"title": "B", "note": "Starts when A is done"}]
    assert row["children"] == [] and got["questions"] == [] and [r["title"] for g in got["later"] for r in g["rows"]] == ["Export"]


def test_a_plan_with_a_stopped_task_moves_to_needs_you():
    files = [taskfile("export/a", "blocked", "export", reason="interrupted"), taskfile("export/b", "running", "export")]
    got = build(files=files)
    [row] = got["needs"]
    assert row["status"] == "1 task needs you, 1 agent is working" and got["working"] == []
    assert row["children"][0]["act"] == {"kind": "retry", "id": "r/export/a", "reason": "interrupted"}


def test_a_plan_that_needs_you_does_not_look_idle_while_others_work():
    files = [taskfile("export/a", "blocked", "export", mtime=at(70)), taskfile("export/b", "running", "export")]
    runs = [run("a", 40, 70, "wt1", task_file="/r/export/a.md"), run("b", 50, 0, "wt2", state="coding", task_file="/r/export/b.md")]
    [row] = build([session(runs)], files)["needs"]
    assert row["status"] == "1 task needs you, 1 agent is working" and row["tone"] == "you" and row["since"] == at(70)
    assert minutes(row["segs"]) == [(40, 100, "run")] and row["dots"] == [[at(40), "start"], [at(70), "you"]]


def test_final_checks_are_running_while_the_watcher_says_so():
    files = [taskfile("a", "running", path="/r/a.md")]
    got = build([session([run("code", 10, 20, task_file="/r/a.md")])], files)
    [row] = got["working"]
    assert row["status"] == "Final checks" and minutes(row["segs"]) == [(10, 20, "done"), (20, 100, "run")]


def test_a_question_task_finds_its_run_by_title():
    files = [taskfile("why", "running", type="investigation", title="Why is it slow?")]
    runs = [run("q", 60, 0, "tmp1", role="Helpers", state="answering", kind="investigation",
                title="investigation: Why is it slow? The hourly")]
    got = build([session(runs)], files)
    assert [(r["title"], r["status"]) for r in got["working"]] == [("Why is it slow?", "Looking into it")]


def test_what_ended_today_is_only_counted():
    files = [taskfile("a", "done", path="/r/a.md"), taskfile("b", "cancelled")]
    got = build([session([run("code", 10, 20, task_file="/r/a.md"), run("x", 5, 9, "wt9")])], files)
    assert got["needs"] == got["working"] == [] and got["finished"] == 2


def test_a_failed_run_that_can_go_again_says_so():
    runs = [run("a", 50, 70, "wt1", state="checks failed", can_rerun=True), run("b", 50, 0, "wt2", state="coding")]
    [row] = build([session(runs)])["working"]
    failed = row["children"][0]
    assert failed["status"] == "Checks failed" and failed["act"] == {"kind": "rerun", "id": "a"}
    assert failed["dots"][-1][1] == "bad"


def test_a_plan_lists_its_tasks_in_working_order():
    files = [taskfile("export/a-join", "planned", "export", after=["b", "c"]), taskfile("export/b", "planned", "export"),
             taskfile("export/c", "planned", "export")]
    assert build(files=files)["needs"][0]["act"]["tasks"] == [
        {"title": "B", "note": ""}, {"title": "C", "note": ""}, {"title": "A-Join", "note": "Starts when both are done"}]


def test_a_task_that_waits_for_the_user_is_not_counted_as_finished():
    files = [taskfile("a", "done", path="/r/a.md")]
    got = build([session([run("code", 10, 20, can_pr=True, task_file="/r/a.md")])], files)
    assert (len(got["needs"]), got["finished"]) == (1, 0)


def test_each_step_names_the_run_whose_log_shows_it():
    runs = [run("code", 10, 20), run("rev", 20, 30, role="Reviews", state="done")]
    [row] = build([session(runs)], blocked=[question()], reports=[{"worktree": "wt", "status": "blocked", "when": at(60)}])["needs"]
    assert [(s["name"], s["run"]) for s in row["steps"]] == [("Code", "code"), ("Review", "rev"), ("Final checks", ""), ("Question", "")]


def test_whatever_needs_the_user_can_be_dismissed():
    ready = session([run("r1", 10, 20, "w2", can_pr=True)], sid="s2")
    files = [taskfile("a", "blocked", reason="no such base"), taskfile("b", "planned"), taskfile("p/c", "planned", plan="p")]
    everything = dict(tasks=[ready], files=files, blocked=[question()])
    got = build(**everything)
    count = lambda got: len(got["questions"]) + sum(len(g["rows"]) for g in got["later"])
    assert count(got) == 4 + 1 and got["dismissed"] == 0
    assert set(got["asking"]) == {"loop-a", f"task-r/a-{int(at(50))}", f"plan-r/b-{int(at(50))}", f"plan-r/p-{int(at(50))}", "pr-r1"}
    assert {r["hide"] for r in got["needs"]} == set(got["asking"])
    for key in got["asking"]:
        left = build(**everything, dismissed={key: ""})
        assert key not in left["asking"] and (count(left), left["dismissed"]) == (4, 1) and left["working"] == []
    gone = build(**everything, dismissed=dict.fromkeys(got["asking"], ""))
    assert gone["needs"] == gone["working"] == [] and gone["dismissed"] == 5
    assert count(build(**everything, dismissed={"task-r/a-1": ""})) == 5        # it stopped again since


def test_a_dismissed_task_stays_in_its_plan_while_the_plan_goes_on():
    files = [taskfile("p/a", "blocked", plan="p"), taskfile("p/b", "running", plan="p"), taskfile("p/c", "done", plan="p")]
    key = f"task-r/p/a-{int(at(50))}"
    got = build(files=files, dismissed={key: ""})
    assert got["needs"] == [] and [c["title"] for c in got["working"][0]["children"]] == ["A", "B", "C"]
    files[1]["status"] = "done"
    assert build(files=files, dismissed={key: ""})["working"] == []            # nothing else is left to do in it


def test_questions_come_one_by_one_with_what_holds_up_the_most_first():
    files = [taskfile("p/a", "blocked", plan="p", path="/r/p/a.md"), taskfile("p/b", "todo", plan="p", after=["a"], path="/r/p/b.md"),
             taskfile("p/c", "todo", plan="p", after=["b"], path="/r/p/c.md"), taskfile("p/d", "todo", plan="p", path="/r/p/d.md")]
    got = build([session([], sid="s9", urgent=True, you="Answer: go on?", last=at(5), turn=at(1))], files,
                blocked=[question(id="loop-x", worktree="x", when=at(20)), question(task="/r/p/a.md", when=at(90))])
    assert [(q["title"], q["of"], q["holds"]) for q in got["questions"]] == [
        ("P/A".split("/")[1], "P", ["B", "C"]), ("My session", "", []), ("Expire listings", "", [])]
    assert got["later"] == []


def test_what_stopped_without_a_question_waits_apart():
    files = [taskfile("a", "blocked", reason="no such base"), taskfile("b", "planned")]
    got = build(files=files, blocked=[question(questions=[], options=[], worktree="x", when=at(95))])
    assert got["questions"] == [] and [[r["title"] for r in g["rows"]] for g in got["later"]] == [["Expire listings"], ["A"], ["B"]]


def test_one_problem_that_stopped_several_tasks_is_one_line():
    files = [taskfile(n, "blocked") for n in ("a", "b", "c")]
    failed = "finish: python -m ruff check .\nfactory-{} line {}: unused name"
    stop = lambda n, when, text: question(id="loop-" + n, worktree=n, task=f"/r/{n}.md", when=at(when), questions=[], options=[], message=text)
    got = build(files=files, blocked=[stop("a", 60, failed.format("a", 3)), stop("b", 70, failed.format("b", 12)),
                                      stop("c", 80, "finish: python -m ruff check .\nsomething else")])
    assert [(g["cause"], [r["task"] for r in g["rows"]]) for g in got["later"]] == [
        ("", ["r/c"]), ("python -m ruff check .", ["r/b", "r/a"])]


def test_a_session_that_asks_does_not_hide_what_its_tasks_ask():
    got = build([session([run("code", 10, 28)], urgent=True, you="Answer: go on?")], blocked=[question()])
    assert {q["title"] for q in got["questions"]} == {"My session", "Expire listings"}


def test_a_task_the_user_stopped_can_go_on_but_does_not_wait_for_them():
    file = taskfile("a", "cancelled", reason="you stopped it")
    row = timeline._lane([run("code", 10, 20, state="stopped", can_rerun=True)], [], file, None, NOW)
    assert row["status"] == "Stopped" and row["act"] == {"kind": "retry", "id": row["task"], "reason": "you stopped it"}
    assert not row["need"]
