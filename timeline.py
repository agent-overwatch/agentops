"""The home screen's lines, one per task on a shared clock, worked out from what dashboard.py already read.

A line is a list of segments [from, to, kind] in epoch seconds: "done" is work, "run" is going on now, "wait" is time
spent waiting for the user. A run starts and ends with its log; the checks and the final review end when loop.py writes
its report, and from a blocked or ready report on, the task waits for the user. `hide` names what a line waits for, so
the user can dismiss that; when something else is asked, the name is a new one."""
import os
import re
import time

import usage

LIVE = ("working", "coding", "answering", "reviewing", "checks", "handing over")
DOING = {"working": "Working", "coding": "Coding", "answering": "Looking into it", "reviewing": "Reviewing",
         "checks": "Running the checks", "handing over": "Switching to another model"}
ENDED = {"checks failed": "Checks failed", "failed": "Failed", "stopped": "Stopped"}
BLANK = {"since": None, "segs": [], "dots": [], "steps": [], "children": [], "act": None, "tone": "", "status": "",
         "need": False, "live": False, "agents": 0, "hide": "", "dismissed": False, "task": "", "of": "", "holds": []}


def _folder(path):
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _merge(segments):
    """Neighbours of one kind become one segment: the main line shows no steps."""
    out = []
    for start, end, kind in segments:
        if out and out[-1][2] == kind:
            out[-1][1] = max(end, out[-1][1])
        elif end > start:
            out.append([start, end, kind])
    return out


def _step(name, note, start, end, kind, dot, run=""):
    return {"name": name, "note": note, "from": start, "to": end, "kind": kind, "dot": dot, "run": run}


def _dismiss(row, dismissed):
    """A line the user dismissed no longer asks for anything."""
    return dict(row, need=False, dismissed=True, tone="") if row["need"] and row["hide"] in dismissed else row


def _name(run):
    if run["role"] == "Reviews":
        return "Review"
    if run["role"] == "Helpers":
        return "Answer"
    return "Fix" if run.get("revision") else "Code"


def _steps(runs, reports):
    """The runs of one task in order, with the final checks and the waiting that the loop's reports date."""
    steps, waiting = [], None
    for when, item in sorted([(r["start"], r) for r in runs] + [(r["when"], r) for r in reports], key=lambda x: x[0]):
        if "role" in item:
            if waiting is not None:
                steps.append(_step("Waited for you", "", waiting, when, "wait", "you"))
            waiting, live, name = None, item["state"] in LIVE, _name(item)
            if name == "Fix" and steps and steps[-1]["name"] == "Review":       # it was sent back
                steps[-1].update(note="Found problems", dot="bad")
            steps.append(_step(name, DOING[item["state"]] if live else ENDED.get(item["state"], ""), when, item["end"],
                               "run" if live else "done", "" if live else "bad" if item["state"] in ENDED else "ok", item["id"]))
        else:
            last = steps[-1]["to"] if steps else when
            if steps and when - last > 5:
                steps.append(_step("Final checks", "", last, when, "done", "ok"))
            waiting = when if item["status"] == "blocked" else None
    return steps


def _lane(runs, reports, file, blocked, now, dismissed=()):
    """One task: its runs in one folder, what loop.py reported about them, and its task file when it has one."""
    runs = sorted(runs, key=lambda r: r["start"])
    last = runs[-1] if runs else None
    status = (file or {}).get("status", "")
    steps = _steps(runs, reports)
    row = dict(BLANK, id="lane-" + (runs[0]["id"] if runs else blocked["id"] if blocked else f"{file['repo']}/{file['name']}"),
               title=file["title"] if file else blocked["title"] if blocked else re.sub(
                   r"^(review of )?[\w-]+: ", "", runs[0]["title"]) if runs[0]["role"] == "Helpers" else runs[0]["title"])
    live = [r for r in runs if r["state"] in LIVE]
    ready = [r for r in runs if r.get("can_pr")]
    row["task"] = task_id = f"{file['repo']}/{file['name']}" if file else ""

    def wait(since, text, act, name, hide):
        steps.append(_step(name, "For you", since, now, "wait", "you"))
        row.update(status=text, tone="you", since=since, need=True, act=act, hide=hide)

    if live:
        now_run = live[-1]
        fixing = now_run.get("revision") and now_run["state"] == "coding"
        row.update(status="Fixing problems" if fixing else DOING[now_run["state"]], since=now_run["start"], live=True,
                   agents=len(live), act={"kind": "run", "stop": now_run["id"] if now_run.get("can_stop") else "",
                                          "now": (now_run.get("events") or [""])[-1]})
    elif blocked and status in ("", "blocked"):       # otherwise it was asked for again, or is being looked into
        wait(blocked["when"], "Has a question" if blocked["questions"] else "Stopped, needs you",
             {"kind": "answer", **{k: blocked[k] for k in ("id", "questions", "options", "message")}},
             "Question" if blocked["questions"] else "Stopped", blocked["id"])
    elif status == "blocked":
        wait(file["mtime"], "Stopped, needs you", {"kind": "retry", "id": task_id, "reason": file["reason"]}, "Stopped",
             f"task-{task_id}-{int(file['mtime'])}")
    elif status in ("running", "diagnosing"):
        since = max(last["end"], *(r["when"] for r in reports)) if last and reports else last["end"] if last else file["mtime"]
        text = "Finding out why it stopped" if status == "diagnosing" else "Final checks" if last else "Starting"
        steps.append(_step(text, "", since, now, "run", ""))
        row.update(status=text, since=since, live=True, agents=1)
    elif status == "todo":
        row.update(status=file["reason"] or "Waiting to start", tone="next", act={"kind": "todo", "id": task_id})
    elif status == "planned":
        wait(file["mtime"], "Ready to start", {"kind": "plan", "id": task_id, "tasks": []}, "Ready to start",
             f"plan-{task_id}-{int(file['mtime'])}")
    elif ready and (file or {}).get("pull_request", True):
        since = max([r["when"] for r in reports if r["status"] == "ready"] or [last["end"]])
        wait(since, "Finished and checked", {"kind": "pr", "id": ready[-1]["id"], "change": ready[-1].get("change", "")}, "Your turn",
             "pr-" + ready[-1]["id"])
    else:
        failed = last and last["state"] in ENDED and status != "done"
        row.update(status=ENDED[last["state"]] if failed else "Cancelled" if status == "cancelled" else "Finished",
                   since=last["end"] if last else file["mtime"], tone="bad" if failed else "done",
                   act={"kind": "retry", "id": task_id, "reason": file["reason"]} if failed and status == "cancelled" else
                   {"kind": "rerun", "id": last["id"]} if failed and last.get("can_rerun") else None)
    row["steps"] = steps
    row["segs"] = _merge([s["from"], s["to"], s["kind"]] for s in steps)
    if row["segs"]:
        end = {"you": "you", "bad": "bad", "done": "ok"}.get(row["tone"], "bad" if row["status"] == "Fixing problems" else "")
        row["dots"] = [[row["segs"][0][0], "start"]]
        if end:
            row["dots"].append([row["segs"][-1][0] if row["segs"][-1][2] != "done" else row["segs"][-1][1], end])
    return _dismiss(row, dismissed)


def _subagent(agent, now):
    live = agent["state"] in LIVE
    end = now if live else agent.get("end") or agent["start"] + agent["seconds"]
    tone = "" if live else "bad" if agent["state"] in ENDED else "done"
    return dict(BLANK, id="agent-" + str(agent["id"]), title=agent["title"], live=live, agents=int(live), tone=tone,
                status=DOING[agent["state"]] if live else ENDED.get(agent["state"], "Finished"),
                since=agent["start"] if live else end, segs=[[agent["start"], end, "run" if live else "done"]],
                dots=[[agent["start"], "start"]] + ([] if live else [[end, "bad" if tone == "bad" else "ok"]]),
                act={"kind": "run", "stop": "", "now": (agent.get("events") or [""])[-1]} if live else None)


def _group(row, children, now):
    """Finishes a line that has lines under it: it needs the user, or runs, when one of them does."""
    needs = sum(c["need"] for c in children)
    row = dict(row, children=children, agents=row["agents"] + sum(c["agents"] for c in children))
    if row["need"]:
        return row
    row["live"] = row["live"] or any(c["live"] for c in children)
    starts = [c["segs"][0][0] for c in children if c["segs"]]
    if needs:
        since = min(c["since"] for c in children if c["need"])
        row.update(need=True, tone="you", since=since, status=f"{needs} task{'s need' if needs > 1 else ' needs'} you")
        first, busy = min(starts, default=since), row["agents"]
        if row["live"]:                                  # one task waits, but the others go on
            row["status"] += f", {busy} agent{'s are' if busy != 1 else ' is'} working"
        row["segs"] = [[first, now, "run"]] if row["live"] else _merge([[first, since, "done"], [since, now, "wait"]])
        row["dots"] = [[first, "start"], [since, "you"]]
    elif row["live"] and not row["segs"] and starts:
        row.update(since=min(starts), segs=[[min(starts), now, "run"]], dots=[[min(starts), "start"]])
    return row


def _after(file, siblings):
    """What a waiting task still waits for, by title."""
    left = [s["title"] for name in file["after"] for s in siblings
            if s["name"].split("/")[-1] == name and s["status"] != "done"]
    if len(left) == len(siblings) - 1 and len(left) > 1:
        return f"Starts when {'both' if len(left) == 2 else 'all the others'} are done"
    return f"Starts when {' and '.join(left)} {'are' if len(left) > 1 else 'is'} done" if left else ""


def _depth(file, files, seen=()):
    """How many tasks in a row come before this one; `seen` ends a circle somebody wrote by hand."""
    before = [f for f in files if f["name"].split("/")[-1] in file["after"] and f["name"] not in seen]
    return 1 + max(_depth(f, files, (*seen, file["name"])) for f in before) if before else 0


def _plan(name, files, lanes, now, dismissed=()):
    order = sorted(range(len(files)), key=lambda i: _depth(files[i], files))
    files, lanes = [files[i] for i in order], [lanes[i] for i in order]
    first = files[0]
    row = dict(BLANK, id=f"plan-{first['repo']}/{name}", title=re.sub(r"[-_]+", " ", name).strip().capitalize())
    if all(f["status"] in ("planned", "cancelled") for f in files) and any(f["status"] == "planned" for f in files):
        open_files = [f for f in files if f["status"] == "planned"]
        since = min(f["mtime"] for f in open_files)
        return _dismiss(dict(row, status="Plan ready to read", tone="you", need=True, since=since, segs=[[since, now, "wait"]],
                    hide=f"{row['id']}-{int(since)}",
                    dots=[[since, "you"]], act={"kind": "plan", "id": f"{first['repo']}/{open_files[0]['name']}", "tasks": [
                        {"title": f["title"], "note": _after(f, files)} for f in open_files]}), dismissed)
    for file, lane in zip(files, lanes):
        if lane["tone"] == "next":
            lane["status"] = _after(file, files) or lane["status"]
    row["status"] = f"{sum(f['status'] == 'done' for f in files)} of {len(files)} tasks finished"
    return _group(row, lanes, now)


def _session(task, children, now):
    start = min(max(task.get("turn") or task["last"], task.get("start") or 0), task["last"])
    row = dict(BLANK, id="session-" + task["id"], title=task["title"], session=task["id"])
    if task["urgent"]:
        asks = task["you"].startswith("Answer")
        row.update(status="Has a question" if asks else "May need your approval", tone="you", need=True, since=task["last"], hide=task["id"],
                   segs=_merge([[start, task["last"], "done"], [task["last"], now, "wait"]]),
                   dots=[[start, "start"], [task["last"], "you"]],
                   act={"kind": "session", "text": (task.get("action") or {}).get("text") or task["you"],
                        "links": (task.get("action") or {}).get("links") or []})
    elif task["state"] == "working" and not task.get("grouped"):
        row.update(status="Working", since=start, live=True, agents=1, segs=[[start, now, "run"]], dots=[[start, "start"]],
                   act={"kind": "run", "stop": "", "now": (task.get("events") or [""])[-1]})
    else:
        done = sum(c["tone"] == "done" for c in children)
        row["status"] = f"{done} of {len(children)} tasks finished"
    return _group(row, children, now)


def _file_of(runs, by_path, files):
    """The task file a folder's runs worked on. A question's runs record no file, so its title has to do."""
    for run in runs:
        if run.get("task_file") and usage.task_key(run["task_file"]) in by_path:
            return by_path[usage.task_key(run["task_file"])]
    for run in runs:
        asked = run["title"].partition(": ")[2]
        for file in files:
            title = " ".join(file["title"].split())[:60]
            if run["role"] == "Helpers" and asked and file["type"] == run.get("kind") and asked.startswith(title):
                return file
    return None


def _held_up(file, files):
    """The titles of the tasks that cannot start before this one is done, in the end."""
    names, held = {file["name"].split("/")[-1]}, []
    near = [f for f in files if f["repo"] == file["repo"] and f["name"].rpartition("/")[0] == file["name"].rpartition("/")[0]]
    for _ in near:
        new = [f for f in near if f not in held and f["status"] in ("todo", "planned") and names.intersection(f["after"])]
        held += new
        names.update(f["name"].split("/")[-1] for f in new)
    return [f["title"] for f in held]


def _waiting(needs, files):
    """What waits for the user, as (questions, the rest): questions one by one, what holds up the most work first. The rest is
    grouped where one problem stopped several tasks."""
    by_id = {f"{f['repo']}/{f['name']}": f for f in files}

    def leaves(row, of=""):
        file, under = by_id.get(row["task"]), [x for c in row["children"] if c["need"] for x in leaves(c, row["title"])]
        return ([dict(row, of=of, children=[], holds=_held_up(file, files) if file else [])] if row["hide"] else []) + under

    def cause(row):
        text = (row["act"].get("message") or row["act"].get("reason") or "").strip()
        return (row["task"].partition("/")[0], re.sub(r"factory-[\w-]+|\d+", "", text)) if row["task"] and text else row["id"]

    rows = [x for r in needs for x in leaves(r)]
    asks = lambda r: r["act"]["kind"] == "session" or bool(r["act"].get("questions"))
    questions = sorted(filter(asks, rows), key=lambda r: (-len(r["holds"]), r["since"]))
    groups = {}
    for row in sorted((r for r in rows if not asks(r)), key=lambda r: (-len(r["holds"]), -r["since"])):
        groups.setdefault(cause(row), []).append(row)
    first = lambda r: re.sub(r"^\w+: ", "", (r["act"].get("message") or r["act"]["reason"]).strip().split("\n")[0])
    return questions, [{"cause": first(g[0]) if len(g) > 1 else "", "rows": g} for g in groups.values()]


def build(tasks, files, blocked, reports, now=None, dismissed=()):
    """{"needs": rows, "working": rows, "questions": ..., "later": ..., "finished": how many ended today, ...} from the sessions,
    task files, blocked tasks and loop reports the dashboard read, without what the user dismissed."""
    now = now or time.time()
    midnight = time.mktime((*time.localtime(now)[:3], 0, 0, 0, 0, 0, -1))
    by_path = {usage.task_key(f["path"]): f for f in files}
    stopped, told, folders, owner = {}, {}, {}, {}
    for item in blocked:
        stopped[_folder(item["worktree"])] = item
    for report in reports:
        told.setdefault(_folder(report["worktree"]), []).append(report)
    for task in tasks:
        for agent in task["agents"]:
            if agent.get("worktree"):
                key = _folder(agent["worktree"])
                folders.setdefault(key, []).append(agent)
                owner[key] = task["id"]
    lanes, seen = {}, {}
    for key in [*folders, *(k for k in stopped if k not in folders)]:
        runs, item = folders.get(key, []), stopped.get(key)
        file = _file_of(runs, by_path, files) or (by_path.get(usage.task_key(item["task"])) if item else None)
        lane = _lane(runs, told.get(key, []), file, item, now, dismissed)
        lane["session"] = owner.get(key, "")
        path = usage.task_key(file["path"]) if file else None
        if path in seen and lanes[seen[path]]["segs"] and lane["segs"][0][0] < lanes[seen[path]]["segs"][0][0]:
            continue                                     # an earlier try of the same task
        if path in seen:
            del lanes[seen[path]]
        lanes[key] = lane
        if file:
            seen[path] = key
    rows, used, plain = [], set(), []              # plain: lines that no folder has, so `lanes` does not list them

    def file_lane(file):
        key = seen.get(usage.task_key(file["path"]))
        used.add(key)
        if not key:
            plain.append(_lane([], [], file, None, now, dismissed))
        return lanes[key] if key else plain[-1]

    plans = {}
    for file in files:
        if file.get("plan"):
            plans.setdefault((file["repo"], file["plan"]), []).append(file)
    for (_, name), members in plans.items():
        made = [file_lane(f) for f in members]
        if any(f["status"] not in ("done", "cancelled") and not m["dismissed"] for f, m in zip(members, made)) or any(
                m["need"] or m["live"] for m in made):
            row = _plan(name, members, made, now, dismissed)
            if row["dismissed"]:
                plain.append(row)
            else:
                rows.append(row)
    for file in files:
        if not file.get("plan") and usage.task_key(file["path"]) not in seen:
            lane = file_lane(file)
            if lane["need"] or lane["live"] or lane["tone"] == "next":
                rows.append(lane)
    for task in tasks:
        mine = [(k, lanes[k]) for k in lanes if k not in used and owner.get(k) == task["id"]]
        fresh = lambda lane: not lane["dismissed"] and (lane["need"] or lane["live"] or (
            lane["segs"] and lane["segs"][-1][1] >= (task.get("turn") or midnight)))
        own = [lane for _, lane in mine if fresh(lane)]
        busy = task["urgent"] or (task["state"] == "working" and not task.get("grouped"))
        subs = [_subagent(a, now) for a in task["agents"] if not a.get("worktree")] if task["id"] else []
        subs = [s for s in subs if s["live"] or (busy and fresh(s))]
        children = sorted(own + subs, key=lambda c: c["segs"][0][0] if c["segs"] else now)
        active = [c for c in children if c["need"] or c["live"]]
        if task["id"] == "standalone-workers" or (not busy and len(children) < 2):
            shown = active
            rows += active
        elif busy or active:
            shown = children
            rows.append(_session(task, children, now))
        else:
            shown = []
        used.update(k for k, lane in mine if any(lane is c for c in shown))
    for key, lane in lanes.items():                      # a stopped task whose runs are too old to be listed
        if key not in used and key not in owner and lane["need"]:
            rows.append(lane)
            used.add(key)
    ended = {f["path"] for f in files if f["status"] == "done" and f["mtime"] >= midnight
             and not lanes.get(seen.get(usage.task_key(f["path"])), BLANK)["need"]}
    file_of = {k: p for p, k in seen.items()}
    finished = len(ended) + sum(1 for k, lane in lanes.items() if lane["tone"] == "done" and k not in used
                                and file_of.get(k) is None and lane["since"] >= midnight)
    needs = sorted((r for r in rows if r["need"]), key=lambda r: r["since"])
    working = sorted((r for r in rows if not r["need"]), key=lambda r: (not r["live"], r["since"] or now))
    questions, later = _waiting(needs, files)
    return {"now": now, "needs": needs, "working": working, "finished": finished,
            "questions": questions, "later": later, "agent_count": sum(r["agents"] for r in rows),
            "asking": [r["hide"] for r in [*questions, *(r for g in later for r in g["rows"])]],
            "dismissed": len({r["hide"] for r in [*lanes.values(), *plain] if r["dismissed"]})}
