"""Live view of worker runs (logs/*.jsonl) and Claude Code sessions and their subagents (~/.claude/projects):
python dashboard.py [port]  ->  http://127.0.0.1:8777"""
import datetime as dt
import glob
import http.server
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse

import config
import hosts
import mcp_tools
import open_pr
import plan
import usage
from adapters import claude_code, opencode
from adapters.claude_code import TAILS, your_move
from adapters.common import LOG_LINES, describe, folder, readable
from taskfile import load_task, set_status

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8777
BUDGET = config.load()["budget"]   # OpenRouter dollars per day
CACHE = {}   # log path -> ((mtime, size), run)
TOKEN = secrets.token_urlsafe(24)   # only the page this server sends out can stop or start workers
LIVE_STAGES = ("coding", "answering", "reviewing", "checks", "handing over")
SLACK = 300   # a worker started this soon after a parallel batch ends is drawn with it
LOCK = threading.Lock()   # the page and the notifier both read, and tail() keeps a position per file
# title and text arrive as environment variables, so nothing from a transcript is ever part of the script
TOAST = """Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$n = New-Object System.Windows.Forms.NotifyIcon
$n.Icon = [System.Drawing.SystemIcons]::Information
$n.Visible = $true
$n.ShowBalloonTip(10000, $env:AO_TITLE, $env:AO_TEXT, 'Info')
Start-Sleep -Seconds 10
$n.Dispose()"""


def opened_documents(tool_input):
    """The knowledge base documents a read or shell command names, as base/path."""
    text = " ".join(str(v) for v in tool_input.values()).replace("\\", "/")
    return [f"{base}/{doc}" for base, doc in re.findall(
        r"\.agentops/kb/\d+-([\w-]+)/([^\s\"']+\.(?:mdx?|txt|rst|adoc|csv|json|ya?ml))\b", text)]


def run_kind(run):
    """What kind of work a run is: development, learning, a task type such as support or investigation, or
    unknown. Newer logs record it; older ones are told apart by what they hold."""
    kind = str(run.get("kind") or "").strip().lower()
    if kind:
        return kind
    if run.get("answer"):       # ask.py titles an answer "<type>: ..." and its review "review of <type>: ..."
        first = re.sub(r"^review of ", "", run["title"].lower()).split(":", 1)[0].strip()
        return first if re.fullmatch(r"[\w-]{1,30}", first) and ":" in run["title"] else "unknown"
    if run["id"].startswith("learn-"):
        return "learning"
    return "development" if run.get("task") else "unknown"     # only run_worker.py records its task file


def parse(path, keep=8):
    name = re.sub(r"-\d{8}-\d{6}$", "", os.path.basename(path)[:-len(".jsonl")])
    run = {"title": name, "worktree": name, "revision": False, "models": [], "events": [], "cost": 0.0,
           "tools": 0, "start": None, "opencode": set(), "seconds": None, "status": None, "gate": None, "session": None, "said": "", "report": "", "skills": None, "given": [], "opened": [], "id": os.path.basename(path)[:-len(".jsonl")]}
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            e = json.loads(line)
        except ValueError:          # a line still being written
            continue
        kind, part = e.get("type"), e.get("part") or {}
        if e.get("sessionID"):
            run["opencode"].add(e["sessionID"])
        if kind == "agentops_start":
            run["start"] = run["start"] or dt.datetime.fromisoformat(e["at"]).timestamp()
            run["models"].append({"name": e["model"].split("/")[-1], "status": "running", "cost": 0.0})
            run.update({k: e[k] for k in ("title", "worktree", "revision", "session", "skills", "pid", "task", "tier", "notes",
                                             "ponytail", "given", "answer", "kind") if k in e})
            run["status"] = run["seconds"] = None
        elif kind == "agentops_end" and run["models"]:
            run["models"][-1]["status"] = run["status"] = e["status"]
            run["seconds"] = e.get("seconds")
        elif kind == "agentops_gate":
            run["gate"] = e["ok"]
        elif part.get("type") == "step-finish":
            run["cost"] += part.get("cost") or 0
            if run["models"]:
                run["models"][-1]["cost"] += part.get("cost") or 0
        elif part.get("type") == "tool":
            run["tools"] += 1
            used = (part.get("state") or {}).get("input") or {}
            run["events"].append(describe(part.get("tool", ""), used))
            if part.get("tool") in ("read", "bash"):
                for doc in opened_documents(used):
                    if doc not in run["opened"]:
                        run["opened"].append(doc)
        elif part.get("type") == "text":
            run["said"] = " ".join(part.get("text", "").split())[:300]
            run["report"] = part.get("text", "").strip()[:2000]
            run["events"].append("says: " + run["said"][:200])
    run["events"] = run["events"][-keep:]
    run["kind"] = run_kind(run)
    return run


def is_review(run):
    """An answering run's title holds the user's own words, so only the reviewer's fixed prefix counts there."""
    if run.get("tier") and not run.get("answer"):
        return run["tier"] == "review"
    title = run["title"].lower()
    return title.startswith("review of ") if run.get("answer") else "review" in title


def stage(run, idle):
    review = is_review(run)
    quiet = 1900 if run.get("answer") else 900      # an answering run writes its log only when the model is done
    if run["status"] is None:
        return "stopped" if idle > quiet else ("reviewing" if review else "answering" if run.get("answer") else "coding")
    if run["status"] == "stopped":
        return "stopped"
    if run["status"] != "done":
        return "failed" if idle > 20 else "handing over"     # the next model in the tier starts right after
    if review or run.get("answer") or run["gate"] is None:
        return "checks" if not (review or run.get("answer")) and idle < 20 else "done"
    return "passed" if run["gate"] else "checks failed"


def blocked_tasks(hours=72):
    """Tasks loop.py stopped and that wait for the user: the newest report of each task, when it is blocked, its
    worktree, repository and task file are still there, and nobody answered it here yet."""
    newest = {}
    for path in glob.glob(os.path.join(HERE, "logs", "loop-*.md")):
        if time.time() - os.path.getmtime(path) > hours * 3600:
            continue
        rid = os.path.basename(path)[:-len(".md")]
        name = re.sub(r"-\d{8}-\d{6}$", "", rid)
        newest[name] = max(newest.get(name, ""), rid)        # the time stamp sorts as text
    out = []
    for rid in newest.values():
        if os.path.exists(os.path.join(HERE, "logs", f"answer-{rid}.md")):
            continue
        path = os.path.join(HERE, "logs", rid + ".md")
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        fields = dict(re.findall(r"^- (status|worktree|repo|task): `?\**(.*?)\**`?$", text, re.M))
        message = re.search(r"^- message: (.*?)\n- branch: ", text, re.S | re.M)
        if (fields.get("status") != "blocked" or not message or not os.path.isdir(fields.get("worktree", ""))
                or not os.path.isdir(fields.get("repo", "")) or not os.path.isfile(fields.get("task", ""))):
            continue
        try:
            title = load_task(fields["task"])["title"]
        except Exception:                   # noqa: BLE001 - a broken task file still shows, by its file name
            title = os.path.basename(fields["task"])
        questions = re.findall(r"^[\s>*-]*QUESTION:\**\s*(.+)$", text, re.M)
        out.append({"id": rid, "title": title, "message": message.group(1).strip()[:6000],
                    "questions": list(dict.fromkeys(q.strip() for q in questions))[:10],
                    "repo": fields["repo"], "task": fields["task"], "worktree": fields["worktree"],
                    "when": os.path.getmtime(path)})
    return sorted(out, key=lambda b: b["when"], reverse=True)


def action_summary(say):
    """What a waiting session wants from the user: the end of its last message, and the links in it."""
    links = re.findall(r"https?://[^\s<>()\[\]`\"']+", say)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", say)
    text = "\n\n".join(re.split(r"\n\s*\n", re.sub(r"\*\*|`", "", text).strip())[-2:])
    return {"text": text[-500:], "links": list(dict.fromkeys(u.rstrip(".,;:!?*") for u in links))[-6:]}


def pipeline(task):
    """Where a session stands: stage 0 Plan, 1 Code, 2 Review, 3 Checks, 4 PR, or None when it has no code work."""
    def at(stage, kind):
        return {"stage": stage, "kind": kind}

    live = [a for a in task["agents"] if a["state"] in ("working", *LIVE_STAGES)]
    working = task["state"] == "working"
    if any(a["role"] == "Reviews" for a in live) or (working and task["final_review"]):
        return at(2, "reviewing")
    if any(a["state"] == "checks" for a in live):
        return at(3, "checks")
    if any(a["role"] == "Coding" for a in live) or (working and task["coded"]):
        return at(1, "coding")
    if working:
        return at(0, "planning")
    coders = [a for a in task["agents"] if a["role"] == "Coding"]
    if coders and coders[-1]["state"] in ("failed", "checks failed", "stopped"):
        return at(3 if coders[-1]["state"] == "checks failed" else 1, "failed")
    if task["prs"]:
        return at(4, "pr")
    if coders and coders[-1]["state"] == "passed":
        return at(3, "idle")
    return at(1 if task["coded"] or coders else None, "idle")


def gist(title, report=""):
    """What a worker does, in plain words: its task title without the "Project 05 -" prefix, or once it has
    reported, the first line of its summary that says more than "Done" or "checks pass" and names no code."""
    title = re.sub(r"^[^-–:]*?\d+\s*[-–:]\s*", "", title, count=1)
    for line in report.splitlines():
        text = re.sub(r"[*#>]", "", re.sub(r"^\s*(?:[-•]|\d+\.)\s*", "", line)).strip().rstrip(":")
        if (" " not in text or len(text) < 15 or re.search(r"`|=|\w[_.]\w", text)
                or re.match(r"(done|summary|all\b.*\bchecks?|both checks|here is|what changed|changes)\b", text, re.I)):
            continue
        return text
    return title


def lanes(agents, grouped=False):
    """One lane per folder when a session's latest worker runs overlap (give or take SLACK seconds);
    [] for a single track."""
    def detail(agent):
        role, state = agent["role"], agent["state"]
        if role == "Reviews":
            return 2, ("reviewing", "reviewing") if state == "reviewing" else ("idle", "reviewed")
        if state in ("coding", "handing over"):
            return 1, ("coding", state)
        if state == "checks":
            return 3, ("checks", "checks")
        if state == "passed":
            return 3, ("idle", "passed")
        if state == "checks failed":
            return 3, ("failed", "checks failed")
        if state in ("failed", "stopped"):
            return 1, ("failed", state)
        return 1, ("idle", state)

    groups = {}
    for a in agents:
        if a["role"] in ("Coding", "Reviews") and "worktree" in a:
            groups.setdefault(a["worktree"], []).append(a)
    windows = []
    for worktree, group in groups.items():
        starts = [a["start"] for a in group]
        windows.append((min(starts), max(a["start"] + a["seconds"] for a in group), worktree, group))
    windows.sort(key=lambda w: w[0])
    clusters = []
    for window in windows:
        if clusters and window[0] <= max(w[1] for w in clusters[-1]) + SLACK:
            clusters[-1].append(window)
        else:
            clusters.append([window])
    if grouped and windows:
        clusters = [windows]
    if not clusters or len(clusters[-1]) < 2:
        return []
    out = []
    for _, _, worktree, group in clusters[-1]:
        group.sort(key=lambda a: a["start"])
        last = group[-1]
        coders = [a for a in group if a["role"] == "Coding"]
        last_coder = coders[-1] if coders else None
        stage, (kind, state) = detail(last)
        out.append({
            "name": (last_coder.get("task") if last_coder else "") or re.split(r"[\\/]", worktree)[-1],
            "model": (last_coder or last)["model"],
            "summary": (last_coder or last).get("summary") or "",
            "title": gist((last_coder or last).get("title") or ""),
            "state": state, "stage": stage, "kind": kind,
            "cost": round(sum(a["cost"] for a in group), 4),
            "rounds": sum(bool(a.get("revision")) for a in coders),
            "live": any(a["state"] in ("working", *LIVE_STAGES) for a in group),
            "task_file": (last_coder or {}).get("task_file") or "", "runs": [a.get("id") for a in group],
        })
    return out


def read_notes(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return readable(f.read(4000))[:2000]
    except (OSError, TypeError):    # no notes recorded, or the file is gone with its worktree
        return ""


def handovers(runs, edits, limit=40):
    """Newest first: where work changed hands and why. Claude taking over is inferred from it editing a
    worker's folder after the worker ran."""
    out, by_tree = [], {}
    for run in sorted(runs, key=lambda r: r["start"]):
        by_tree.setdefault(run["worktree"], []).append(run)
    for tree, group in by_tree.items():
        def note(when, what, why, notes=""):
            out.append({"when": when, "task": folder(tree), "what": what, "why": why, "notes": notes})
        rounds = 0
        for run in group:
            review = is_review(run)
            models = run["models"]
            for old, new in zip(models, models[1:]):
                note(run["start"], f"{old['name']} \u2192 {new['name']}", f"first model {old['status']}")
            if review:
                continue
            rounds += 1
            if run["revision"]:
                note(run["start"], "sent back to the coder", f"review notes, round {rounds}",
                     read_notes(run.get("notes")))
            if run["gate"] is False:
                over = rounds >= 2
                note(run["start"] + (run["seconds"] or 0), "should go to Claude" if over else "checks failed",
                     f"still failing after {rounds} rounds" if over else "the task's checks did not pass")
        coded = [r for r in group if not is_review(r)]
        if not coded:
            continue
        inside = os.path.normcase(os.path.abspath(tree)) + os.sep
        finished = coded[0]["start"] + (coded[0]["seconds"] or 0)
        taken = sorted(w for w, path in edits
                       if w > finished and os.path.normcase(os.path.abspath(path)).startswith(inside))
        if taken:
            before = [r for r in group if r["start"] < taken[0]][-1]
            why = ("after failed checks" if before["gate"] is False else
                   "after a review" if is_review(before) else "after the coder finished")
            note(taken[0], "Claude took over", why, readable(before.get("report", "")) if why == "after a review" else "")
    return sorted(out, key=lambda h: h["when"], reverse=True)[:limit]


def add_claude(totals, t):
    row = totals.setdefault(t["model"], {"out": 0, "in": 0})
    row["out"] += sum(t["out"].values())
    row["in"] += sum(t["in"].values())


def agent_log(agent_id):
    """The last lines of one agent's log. The id is only compared, never used as a path."""
    for path in glob.glob(os.path.join(HERE, "logs", "*.jsonl")):
        if os.path.basename(path) == agent_id + ".jsonl":
            return parse(path, LOG_LINES)["events"]
    if agent_id in opencode.CACHE:
        return opencode.log(agent_id)
    with LOCK:
        return next((list(t["events"]) for path, t in TAILS.items()
                     if os.path.basename(path) == agent_id + ".jsonl"), [])


def _inside_logs(path):
    try:
        root = os.path.abspath(os.path.join(HERE, "logs"))
        return bool(path) and os.path.commonpath([os.path.abspath(path), root]) == root
    except ValueError:          # another drive
        return False


def task_paths(repos):
    """Task file path by `<repo name>/<path under tasks/>`; only files the watcher scans."""
    out = {}
    for repo, entry in (repos or {}).items():
        folder, root = entry["path"], entry["tasks"]
        if not (os.path.isdir(folder)
                and hosts.git(folder, "rev-parse", "--is-inside-work-tree").strip() == "true"):
            continue                        # the watcher skips a path that is not a git repository
        for file in sorted(glob.glob(os.path.join(root, "**", "*.md"), recursive=True)):
            out[f"{repo}/{os.path.relpath(file, root)[:-3].replace(os.sep, '/')}"] = file
    return out


def taskfiles(repos, records=()):
    """Every task file the watcher scans that has a status, with the tokens and list price of its model calls, and of
    the whole plan it belongs to (planning included)."""
    by_task, by_folder, plans = {}, {}, {}
    for r in records:
        if r.get("task"):
            key = usage.task_key(r["task"])
            by_task.setdefault(key, []).append(r)
            by_folder.setdefault(os.path.dirname(key), []).append(r)
    out = []
    for task_id, path in task_paths(repos).items():
        try:
            task = load_task(path)
            when = os.path.getmtime(path)
        except (OSError, UnicodeDecodeError, ValueError):    # a file that cannot be read is skipped
            continue
        if not task["status"]:
            continue
        repo, _, name = task_id.partition("/")
        key = usage.task_key(path)
        folder = os.path.dirname(key)
        if folder not in plans and os.path.isfile(os.path.join(os.path.dirname(path), "PLAN.md")):
            plans[folder] = usage.spent(by_folder.get(folder, []))
        out.append({"repo": repo, "name": name, "spent": usage.spent(by_task.get(key, [])), "plan_spent": plans.get(folder),
                    "title": task["title"], "type": task["type"], "after": task["after"], "status": task["status"], "from": task["from"],
                    "reason": task["reason"], "result": task["result"] if _inside_logs(task["result"]) else "",
                    "mtime": when})         # the page groups "done today" by it
    return out


def state(hours=24):
    with LOCK:
        return read_state(hours)


def read_state(hours):
    now = time.time()
    runs = []
    for path in glob.glob(os.path.join(HERE, "logs", "*.jsonl")):
        if os.path.basename(path) == "usage.jsonl":     # a record per model call, not a worker run
            continue
        st = os.stat(path)
        if now - st.st_mtime > hours * 3600:
            continue
        key = (st.st_mtime, st.st_size)
        if CACHE.get(path, (None,))[0] != key:
            CACHE[path] = (key, parse(path))
        runs.append((st, CACHE[path][1]))
    batches = {}
    for manifest in glob.glob(os.path.join(HERE, "logs", "*.pipeline.json")):
        try:
            with open(manifest, encoding="utf-8") as stream:
                batch = json.load(stream)
            for rid in batch["runs"]:
                batches[rid] = (os.path.basename(manifest).split(".")[0], batch["title"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    tasks = claude_code.sessions(hours, now)
    skip = {i for _, run in runs for i in run["opencode"]}
    try:
        tasks.update(opencode.sessions(hours, now, skip))
    except (opencode.sqlite3.Error, ValueError) as e:       # a changed or locked database must not blank the board
        print(f"opencode: {e}", file=sys.stderr) if sys.stderr else None
    # The board only needs `hours`, but the usage panels reach back 30 days: read the planner sessions that far too.
    plan_tasks = tasks
    if hours < 30 * 24:
        plan_tasks = claude_code.sessions(30 * 24, now)
        try:
            plan_tasks.update(opencode.sessions(30 * 24, now, skip))
        except (opencode.sqlite3.Error, ValueError) as e:
            print(f"opencode: {e}", file=sys.stderr) if sys.stderr else None
    all_usage = usage.within(usage.read(os.path.join(HERE, "logs", "usage.jsonl"))
                             + usage.planner(plan_tasks.values()), 30)
    by_run = {}
    for r in all_usage:
        if r.get("run"):
            by_run.setdefault(os.path.basename(r["run"]).removesuffix(".jsonl"), []).append(r)
    spent, workers, claude = 0.0, {}, {}
    for task in tasks.values():
        prs = {}
        task["coded"] = any(t["coded"] for t in task["used"])
        for t in task.pop("used"):
            prs.update(t["prs"])
            task["edits"] += t["edits"]
            if t["model"]:
                add_claude(claude, t)
        task["prs"] = []
        for url, label in prs.items():
            status = hosts.pr_state(url)
            task["prs"].append({"url": url, "label": f"{label} ({status})" if status else label})
    for st, run in runs:
        if run["start"] is None:
            continue
        what = stage(run, now - st.st_mtime)
        live = what in LIVE_STAGES
        if dt.date.fromtimestamp(run["start"]) == dt.date.today():
            spent += run["cost"]
            for m in run["models"]:
                row = workers.setdefault(m["name"], {"cost": 0.0, "runs": 0})
                row["cost"] += m["cost"]
                row["runs"] += 1
        batch = batches.get(run["id"])
        key, title = batch or ("standalone-workers", "Workers with no Claude session recorded")
        task = tasks.get(key) if batch else (tasks.get(run["session"]) or tasks.get(key))
        if task is None:
            # The group ID opens the pipeline. Individual run IDs still resolve logs.
            task = tasks[key] = {
                "title": title, "model": None, "agents": [],
                "state": "working" if live else "done", "events": run["events"], "last": 0,
                "skills": [], "prs": [], "harness": "Agent Ops", "issue": None,
                "final_review": False, "project": title if batch else "", "grouped": bool(batch),
                "coded": False, "transcript": None, "cost": 0.0, "tokens": 0,
                "used": [], "runs": [], "edits": []}
        if batch or key == "standalone-workers" and task is tasks.get(key):
            if live:
                task["state"] = "working"
            task["events"] = [a["title"] + " - " + a["state"] for a in task["agents"]] + [run["title"] + " - " + what]
        task["runs"].append(run)
        task["cost"] += run["cost"]
        task["last"] = max(task["last"], st.st_mtime)
        seconds = run["seconds"] if run["seconds"] is not None else round((now if live else st.st_mtime) - run["start"])
        task_file = run.get("task") or ""
        task["agents"].append({
            "role": "Reviews" if is_review(run) else "Helpers" if run.get("answer") else "Coding", "kind": run["kind"],
            "title": run["title"],
            "model": " \u2192 ".join(m["name"] for m in run["models"]), "state": what, "start": run["start"],
            "seconds": seconds, "tools": run["tools"], "usage": f"${run['cost']:.4f}",
            "spent": usage.spent(by_run.get(run["id"], [])), "task_file": task_file,
            "worktree": run["worktree"],
            "task": os.path.basename(task_file)[:-3] if task_file.endswith(".md") else "",
            "revision": bool(run["revision"]), "cost": run["cost"],
            "summary": gist(run["title"], "" if live else run["report"]),
            "handed": "folder " + re.split(r"[\\/]", run["worktree"])[-1], "returned": run["said"] if not live else "",
            "events": run["events"], "skills": run["skills"], "given": run["given"], "opened": run["opened"], "id": run["id"], "report": readable(run["report"]),
            "can_stop": live and bool(run.get("pid")), "can_rerun": can_rerun(run, what),
            "can_pr": not task["prs"] and os.path.isfile(open_pr._marker(run["worktree"])),
            "can_fix": can_fix(run, what)})
    for key, task in tasks.items():
        task["agents"].sort(key=lambda a: a["start"])
        busy = sum(a["state"] in ("working", *LIVE_STAGES) for a in task["agents"])
        t = task.pop("transcript")
        task["busy"] = busy
        task["kinds"] = sorted({a["kind"] for a in task["agents"] if a.get("kind")})   # Claude subagents have none
        task["handovers"] = handovers(task.pop("runs"), task.pop("edits"))
        task["usage_total"] = usage.spent([r for r in all_usage if r.get("session") == key]      # else: its workers' runs
                                          or [r for a in task["agents"] for r in by_run.get(a.get("id"), [])])
        names = {"app": "OpenCode", "agent": "OpenCode"} if task.get("harness") == "OpenCode" else {}
        task["urgent"], task["you"] = (your_move(t, task["state"] == "working", now - task["last"], busy, **names) if t
                                       else (False, "Nothing"))
        task["action"] = action_summary(t["say"]) if task["urgent"] else None
        task["pipeline"] = pipeline(task)
        task["lanes"] = lanes(task["agents"], task.get("grouped", False))
        for lane in task["lanes"]:           # by task, so the final verdict counts; by run, for older review records
            file, ids = usage.task_key(lane.pop("task_file")), set(lane.pop("runs"))
            lane["spent"] = usage.spent([r for r in all_usage if file and usage.task_key(r.get("task")) == file
                                         or r.get("run") and os.path.basename(r["run"]).removesuffix(".jsonl") in ids])
    for key, task in tasks.items():
        if not task.get("grouped") or not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            continue
        try:
            with open(os.path.join(HERE, "logs", key + ".queue.json"), encoding="utf8") as stream:
                queue = json.load(stream)
            with open(os.path.join(HERE, "logs", key + ".pipeline.json"), encoding="utf8") as stream:
                queue["features"] = json.load(stream).get("features", [])
            task["queue"] = queue
            if queue["stage"] not in ("Ready", "Blocked"):
                task["state"] = "working"
        except (OSError, ValueError, KeyError):
            continue
    order = sorted(tasks.items(), key=lambda kv: (kv[0] != "", kv[1]["state"] == "working" or kv[1]["busy"] > 0, kv[1]["last"]),
                   reverse=True)
    panels = {}
    for name, days in (("today", 1), ("7", 7), ("30", 30)):
        rows = usage.group(usage.within(all_usage, days))
        panels[name] = {"rows": rows, "total": usage.totals(rows)}
    try:
        cfg = config.load()
        repos, settings_error = cfg.get("repos"), "\n".join(cfg.get("warnings", []))
        types = ["development", *cfg.get("task_types", {})]
        mcp = mcp_tools.view(cfg)
    except Exception as e:              # noqa: BLE001 - a broken settings file must not blank the board
        repos, settings_error, mcp, types = {}, str(e), [], ["development"]
    return {"tasks": [dict(v, id=k) for k, v in order], "today": spent, "budget": BUDGET, "workers": workers,
            "claude": claude, "usage": panels, "mcp": mcp, "blocked": blocked_tasks(), "taskfiles": taskfiles(repos, all_usage),
            "settings_error": settings_error, "repos": list(repos or {}), "types": types}


PAGE = r"""<!doctype html><meta charset="utf-8"><title>agentops</title><meta name="viewport" content="width=device-width">
<style>
body{font:14px system-ui;margin:20px auto;max-width:1200px;padding:0 16px;background:#0f1216;color:#e6e6e6}
h1{font-size:18px}h2{font-size:14px;margin:18px 0 8px}.dim{color:#8b949e}
details{margin:0 0 14px;border:1px solid #262d35;border-radius:12px;background:#141820}
summary{cursor:pointer;padding:12px 16px;font-weight:600}
.line{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:14px;align-items:center}
.card{border:1px solid #262d35;border-radius:10px;background:#141820;padding:10px 14px;margin-bottom:8px;cursor:pointer}
.card:hover{border-color:#4a5560}.card.urgent{border:2px solid #f2a623;background:#2b2314}
.names{display:flex;justify-content:space-between;font-size:12px;color:#8b949e}
.track{display:flex;align-items:center}.dot{flex:none;width:12px;height:12px;border-radius:50%;border:2px solid #4a5560}
.rail{flex:1;height:2px;background:#333c46}.done{background:#8b949e;border-color:#8b949e}
.dot.now{width:20px;height:20px;border:0}.coding,.answering,.planning{background:#4c8dff}.reviewing{background:#a78bfa}
.checks{background:#2fbf9b}.failed{background:#e05d5d}.pr{background:#3fa55f}.idle{background:#8b949e}
.waiting{background:#f2a623}.dot.now.coding,.dot.now.reviewing,.dot.now.checks{animation:pulse 1.4s ease-in-out infinite}
@keyframes pulse{50%{opacity:.45}}
.chip{display:inline-block;border:1px solid #333c46;border-radius:6px;padding:0 6px;margin-right:6px;font-size:11px;
color:#b8c0c8;background:none;cursor:pointer}
a{color:#4c8dff;margin-right:10px}.doing{margin-top:2px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.box{border:1px solid #333c46;border-radius:10px;background:#1b2028;padding:10px 12px;margin-bottom:8px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;align-items:start}
.col h3{font-size:13px;margin:12px 0 6px}.agent{cursor:pointer;font-size:13px}.agent.live{border-color:#4c8dff}
.tag{display:inline-block;padding:0 8px;border-radius:9px;background:#2c333b;font-size:11px;margin-left:6px}
.live .tag{background:#1f4a8a}.tag.passed,.tag.done{background:#1d5c36}.tag.failed,.tag.checksfailed,.tag.stopped{background:#7a2a2a}
.kind{display:inline-block;border:1px solid;border-radius:5px;padding:0 6px;margin-right:6px;font-size:11px;font-weight:700;
letter-spacing:.04em;background:none;cursor:pointer}
.kind.development{color:#4c8dff}.kind.investigation{color:#2fbf9b}.kind.support{color:#f2a623}.kind.learning{color:#c4b8ff}
.kind.unknown,.kind.other{color:#8b949e}.kind.on{background:#2c333b}
.skill{display:inline-block;border:1px solid #4a4270;color:#c4b8ff;border-radius:6px;padding:0 6px;margin:2px 4px 0 0}
.ask{white-space:pre-wrap;word-break:break-word}
.small{font-size:12px;color:#8b949e;margin-top:3px;word-break:break-word}
pre{font-size:11px;white-space:pre-wrap;word-break:break-all;color:#b8c0c8;margin:6px 0 0;max-height:320px;overflow:auto}
.noted{cursor:help;text-decoration:underline dotted #8b949e}
#tip{position:fixed;z-index:9;max-width:min(640px,90vw);max-height:45vh;overflow:auto;white-space:pre-wrap;
word-break:break-word;font-size:12px;padding:10px 12px;background:#1b2028;border:1px solid #4a5560;border-radius:8px}
button{margin:6px 6px 0 0;background:#2c333b;color:#e6e6e6;border:1px solid #4a5560;border-radius:6px;cursor:pointer}
.past{margin-top:14px;overflow-x:auto}.past table{margin:6px 0 0}
table{border-collapse:collapse;margin:0 16px 12px;font-size:13px}td,th{padding:3px 18px 3px 0;text-align:left}
.near{color:#f2a623}.over{color:#ff6b6b;font-weight:700}
.branches{display:block;width:100%;overflow:visible;font:11px system-ui}
.graph{position:relative}.graph svg{position:absolute;left:0;top:0}
.blabel{position:absolute;font-size:11px;line-height:13px;white-space:nowrap;color:#b8c0c8}
.blabel.name{left:calc(25% + 6px);width:calc(25% - 12px);overflow:hidden;text-overflow:ellipsis}
.blabel.said{left:calc(50% + 10px);right:0;display:flex;gap:6px}
.blabel.said span{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis}
.blabel.said i{flex:none;font-style:normal;color:#6e7781}
.answer{border:2px solid #f2a623;background:#2b2314}.answer textarea{width:100%;box-sizing:border-box;min-height:70px;
margin-top:8px;background:#0f1216;color:#e6e6e6;border:1px solid #4a5560;border-radius:6px;font:13px system-ui}
#newtask input,#newtask select{background:#0f1216;color:#e6e6e6;border:1px solid #4a5560;border-radius:6px;
font:13px system-ui;margin:4px 6px 0 0;padding:2px 6px}
#newtask textarea{width:100%;box-sizing:border-box;min-height:60px;margin-top:8px;background:#0f1216;color:#e6e6e6;
border:1px solid #4a5560;border-radius:6px;font:13px system-ui}
.answer ul{margin:6px 0;padding-left:20px}
.breathe{animation:breathe 2s ease-in-out infinite}@keyframes breathe{50%{opacity:.3}}
@media (prefers-reduced-motion:reduce){.breathe,.dot.now{animation:none!important}}
</style><h1>agentops <span id="sum" class="dim"></span></h1><div id="settings" class="over"></div><div id="usage"></div><div id="newtask"></div><div id="tasks"></div><div id="tools"></div><div id="board"></div><div id="tip" hidden></div>
<script>
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const LIVE = ['working','coding','answering','reviewing','checks','handing over'];
const STAGES = ['Plan', 'Code', 'Review', 'Checks', 'PR'];
const dur = s => s < 60 ? s + 's' : s < 3600 ? Math.floor(s / 60) + 'm ' + s % 60 + 's' : Math.floor(s / 3600) + 'h';
const open = new Map(), shown = new Map(), logs = {};   // shown: card key -> agent id
let filter = null, kindFilter = null, showIdle = false, last = '';
const drafts = {};   // answers being typed survive the redraws
const KINDS = {development: 'DEV', investigation: 'INVESTIGATE', support: 'SUPPORT', learning: 'LEARN', unknown: 'UNKNOWN'};
const kindBadge = (kind, tag = 'span') => !kind ? '' :
  `<${tag} class="kind ${esc(kind in KINDS ? kind : 'other')} ${kind === kindFilter ? 'on' : ''}"${
  tag === 'button' ? ` data-kind="${esc(kind)}" title="Show only this kind of work"` : ''}>${esc(KINDS[kind] || String(kind).toUpperCase())}</${tag}>`;
const skills = list => `<div class="small">skills: ${list === null ? 'not recorded' : list.length ?
  list.map(s => `<span class="skill">${esc(s)}</span>`).join('') : 'none loaded'}</div>`;
const used = a => !(a.given || []).length ? '' : `<div class="small">given: ${a.given.map(esc).join(', ')}${
  a.given.some(g => g.startsWith('knowledge base ')) ?
  '<br>opened: ' + (a.opened.length ? a.opened.map(esc).join(', ') : 'no documents from the knowledge base') : ''}</div>`;
function box(a, key) {
  const live = LIVE.includes(a.state);
  return `<div class="box agent ${live ? 'live' : ''}" data-key="${esc(key)}" data-id="${esc(a.id)}">${kindBadge(a.kind)}<b>${esc(a.title)}</b>
    <span class="tag ${a.state.replace(' ', '')}">${esc(a.state)}</span>
    <div class="small">${esc(a.model)} - ${dur(a.seconds)} - ${a.tools} tool calls - ${tokens(a.spent) || esc(a.usage)}</div>
    ${skills(a.skills)}${used(a)}
    ${a.handed ? `<div class="small">&#8595; handed: ${esc(a.handed.slice(0, 90))}</div>` : ''}
    ${a.returned ? `<div class="small">&#8593; returned: ${esc(a.returned.slice(0, 110))}</div>` : ''}
    ${live && a.events.length ? `<div class="small">now: ${esc(a.events.at(-1).slice(0, 90))}</div>` : ''}
    ${a.can_stop ? `<button data-act="stop" data-id="${esc(a.id)}">Stop</button>` : ''}
    ${a.can_rerun ? `<button data-act="rerun" data-id="${esc(a.id)}">Re-run</button>` : ''}
    ${a.can_pr ? `<button data-act="open_pr" data-id="${esc(a.id)}">Open PR</button>` : ''}
    ${shown.has(key) ? `<pre data-log="${esc(key)}">${(logs[a.id] || a.events).map(esc).join('\n')}</pre>` : ''}</div>`;
}
function column(t, name) {
  const all = t.agents.filter(a => a.role === name);
  const live = all.filter(a => LIVE.includes(a.state)), rest = all.filter(a => !LIVE.includes(a.state));
  const list = live.concat(rest.slice(-4).reverse()), hidden = all.length - list.length;
  if (!all.length) return '';
  return `<div class="col"><h3>${name} (${all.length})</h3>` +
    list.map(a => box(a, t.id + a.title + a.start)).join('') +
    (hidden ? `<div class="small">+ ${hidden} earlier</div>` : '') + '</div>';
}
const k = n => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'k' : n;
const tokens = u => !u || !u.calls ? '' :
  `${k(u.input)} in / ${k(u.output)} out / ${k(u.cache_read)} cache read / ${k(u.cache_write)} cache write` +
  ` \u00b7 list ${esc(u.list_label || 'no price')}`;
const sessusage = t => tokens(t.usage_total) && ' \u00b7 ' + tokens(t.usage_total);
// short, for a lane: the list price, with a + when a model in it has no price
const price = l => !l.spent || !l.spent.calls ? `$${l.cost.toFixed(2)}` : l.spent.list_label === 'no price' ? 'no price' :
  `$${l.spent.list.toFixed(2)}${l.spent.unpriced.length ? '+' : ''}`;
let period = 'today';
function money(d) {
  const share = d.today / d.budget, cls = share >= 1 ? 'over' : share >= 0.8 ? 'near' : 'dim';
  const panel = d.usage[period] || {rows: [], total: {}};
  const cells = r => `<tr><td>${esc(r.role)}</td><td>${esc(r.model)}</td><td>${r.calls}</td>` +
    `<td>${k(r.input)}</td><td>${k(r.output)}</td><td>${k(r.cache_read)}</td><td>${k(r.cache_write)}</td>` +
    `<td>${esc(r.paid_label || '')}</td><td>${esc(r.list_label || '')}</td></tr>`;
  const total = panel.total || {};
  const isOpen = open.get('usage') ?? false;
  const buttons = [['today', 'Today'], ['7', '7 days'], ['30', '30 days']].map(([key, label]) =>
    `<button class="chip" data-period="${key}" style="${period === key ? 'border-color:#4c8dff;color:#fff' : ''}">${label}</button>`).join('');
  usage.innerHTML = `<details data-id="usage" ${isOpen ? 'open' : ''}><summary>Usage
    <span class="${cls}">$${d.today.toFixed(2)} of $${d.budget.toFixed(2)} OpenRouter today${share >= 1 ?
      ' - over budget' : share >= 0.8 ? ' - close to the limit' : ''}</span></summary>
    <div class="small" style="margin:0 16px 6px">${buttons}</div>
    <div class="past"><table><tr><th>Role</th><th>Model</th><th>Calls</th><th>Input</th><th>Output</th>
      <th>Cache read</th><th>Cache write</th><th>Paid</th><th>List price</th></tr>
      ${panel.rows.map(cells).join('') || '<tr><td colspan="9" class="dim">No model calls in this period.</td></tr>'}
      ${panel.rows.length ? `<tr><td class="dim">Total</td><td></td><td>${total.calls}</td><td>${k(total.input)}</td>
        <td>${k(total.output)}</td><td>${k(total.cache_read)}</td><td>${k(total.cache_write)}</td>
        <td>${esc(total.paid_label || '')}</td><td>${esc(total.list_label || '')}</td></tr>` : ''}</table></div>
    <div class="small" style="margin:0 16px 10px">List price is what the API would charge; not a bill.</div></details>`;
}
function showTools(d) {
  const list = d.mcp || [], isOpen = open.get('tools') ?? false;
  const rows = list.map(s => s.error
    ? `<tr><td>${esc(s.name)}</td><td class="near" colspan="2">${esc(s.error)}</td></tr>`
    : s.tools.map(t => `<tr><td>${esc(s.name)}</td><td>${t.allowed ? 'allowed' : ''}</td>
      <td>${esc(t.name)} <span class="dim">${esc(t.description)}</span></td></tr>`).join('')).join('');
  const count = list.reduce((n, s) => n + s.tools.length, 0);
  const at = list.map(s => s.at).filter(Boolean).sort().at(-1);
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  document.getElementById('tools').innerHTML = `<details data-id="tools" ${isOpen ? 'open' : ''}><summary>Tools
    <span class="dim">${plural(list.length, 'server')}, ${plural(count, 'tool')}${list.some(s => s.error) ? ' - some not listed' : ''}${at ? ' - listed ' + esc(at) : ''}</span></summary>
    <table><tr><th>Server</th><th>Allowed</th><th>Tool</th></tr>${rows || '<tr><td colspan="3" class="dim">No MCP servers registered.</td></tr>'}</table></details>`;
}
function tasklist(d) {
  const groups = {planned: [], running: [], todo: [], blocked: [], done: [], cancelled: []};
  const today = new Date().toDateString();
  for (const t of d.taskfiles) {
    if (t.status === 'done') { if (new Date(t.mtime * 1000).toDateString() === today) groups.done.push(t); }
    else if (groups[t.status === 'diagnosing' ? 'running' : t.status]) groups[t.status === 'diagnosing' ? 'running' : t.status].push(t);
  }
  const plans = new Set(), folder = t => t.repo + '/' + t.name.split('/').slice(0, -1).join('/');
  const first = t => !plans.has(folder(t)) && plans.add(folder(t));         // one Start button per plan
  const byPlan = {};
  for (const t of d.taskfiles) if (t.plan_spent) (byPlan[folder(t)] ??= []).push(t);
  const ended = t => t.status === 'done' || t.status === 'cancelled';
  const shownPlans = Object.entries(byPlan).filter(([, ts]) => ts.some(t => !ended(t) || new Date(t.mtime * 1000).toDateString() === today));
  const planCol = !shownPlans.length ? '' : `<div class="col"><h3>Plans (${shownPlans.length})</h3>` + shownPlans.map(([name, ts]) =>
    `<div class="box"><b>${esc(name)}</b><div class="small">${ts.filter(t => t.status === 'done').length} of ${ts.length} tasks done</div>
      <div class="small">${tokens(ts[0].plan_spent) || 'no model calls yet'}</div></div>`).join('') + '</div>';
  const body = planCol + ['planned', 'running', 'todo', 'blocked', 'done', 'cancelled'].filter(s => groups[s].length).map(s =>
    `<div class="col"><h3>${s[0].toUpperCase() + s.slice(1)} (${groups[s].length})</h3>` +
    groups[s].map(t => `<div class="box"><b>${esc(t.title)}</b> <span class="tag ${esc(t.status)}">${esc(t.status)}</span>
      <div class="small">${t.type === 'development' ? '' : esc(t.type) + ' - '}${esc(t.repo)}/${esc(t.name)}${t.after.length ? ' - after ' + esc(t.after.join(', ')) : ''}${t.from ? ' - from ' + esc(t.from) : ''}</div>
      ${tokens(t.spent) ? `<div class="small">${tokens(t.spent)}</div>` : ''}
      ${t.reason ? `<div class="small">${esc(t.reason)}</div>` : ''}
      ${t.result ? `<div class="small">${esc(t.result)}</div>` : ''}
      ${t.status === 'blocked' || t.status === 'cancelled' ? `<button data-act="retry" data-id="${esc(t.repo + '/' + t.name)}">Retry</button>` : ''}
      ${t.status === 'planned' && first(t) ? `<button data-act="start" data-id="${esc(t.repo + '/' + t.name)}">Start plan</button>` : ''}
      ${t.status === 'todo' || t.status === 'planned' ? `<button data-act="cancel" data-id="${esc(t.repo + '/' + t.name)}">Cancel</button>` : ''}</div>`).join('') + '</div>').join('');
  return `<details data-id="tasks" ${open.get('tasks') ? 'open' : ''}><summary>Tasks (${d.taskfiles.length})</summary>
    ${body ? `<div class="cols">${body}</div>` : '<div class="small">No task files.</div>'}</details>`;
}
function newTask(d) {
  if (!d.repos.length) return '';
  const was = (k, start = '') => esc(drafts['new-' + k] ?? start);      // what was typed outlives a redraw
  const field = (k, ph, start) => `<input data-field="${k}" data-draft="new-${k}" placeholder="${esc(ph)}" value="${was(k, start)}">`;
  return `<details data-id="newtask" ${open.get('newtask') ? 'open' : ''}><summary>New task</summary><div class="box">
    <select data-field="repo" data-draft="new-repo">${d.repos.map(r => `<option ${drafts['new-repo'] === r ? 'selected' : ''}>${esc(r)}</option>`).join('')}</select>
    ${field('name', 'file name (letters, digits, _ and -)')}
    ${field('title', 'title')}
    <select data-field="type" data-draft="new-type">${d.types.map(t => `<option ${drafts['new-type'] === t ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>
    ${field('allowed', 'development only: files it may change, e.g. dashboard.py, tests/*')}
    ${field('checks', 'checks, e.g. python -m pytest -q tests | python -m ruff check .')}
    ${field('tier', 'tier', 'cheap')}
    <textarea data-field="body" data-draft="new-body" placeholder="instructions for the worker">${was('body')}</textarea>
    <button data-act="new_task">Create task</button></div></details>`;
}
function past(t) {
  if (!t.handovers.length) return '<div class="small past">No handovers or escalations in this session.</div>';
  const rows = t.handovers.map(h => `<tr ${h.notes ? `class="noted" data-tip="${esc(h.notes)}"` : ''}><td class="dim">${new Date(h.when * 1000).toLocaleTimeString()}</td>
    <td>${esc(h.task)}</td><td>${esc(h.what)}</td><td class="dim">${esc(h.why)}</td></tr>`).join('');
  return `<div class="past"><b>Handovers and escalations</b><table><tr><th>Time</th><th>Task</th>
    <th>What happened</th><th>Why</th></tr>${rows}</table></div>`;
}
const link = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(label)}</a>`;
const links = t => (t.issue ? link(t.issue.url, 'issue ' + t.issue.label) : '') +
  t.prs.slice(-3).map(p => link(p.url, 'PR ' + p.label)).join('');
const busy = t => t.state === 'working' || t.busy > 0;
const repoOf = t => (t.issue || t.prs.at(-1))?.label.split(/[#!]/)[0] || t.project;   // worktree folders make poor tags
const tags = t => [...new Set([repoOf(t), t.issue && '#' + t.issue.url.split('/').at(-1)].filter(Boolean))];
const chips = t => t.kinds.map(kind => kindBadge(kind, 'button')).join('') +
  (t.id ? `<button class="chip" data-copy="${esc(t.id)}" title="Copy session ID">${esc(t.id.slice(0, 4))}</button>` : '') +
  (t.harness ? `<span class="chip">${esc(t.harness)}</span>` : '') +
  tags(t).map(g => `<button class="chip" data-tag="${esc(g)}">${esc(g)}</button>`).join('');
const ago = t => t ? dur(Math.max(0, Math.round(Date.now() / 1000 - t))) + ' ago' : '';
function doing(t) {
  if (t.queue) return t.queue.stage + ' · round ' + t.queue.round;
  if (t.urgent) return 'Needs you: ' + t.you.replace(/^Answer: /, '');
  const review = t.agents.filter(a => a.role === 'Reviews' && LIVE.includes(a.state)).at(-1);
  if (review) {
    const coder = t.agents.filter(a => a.role === 'Coding' && a.handed === review.handed).at(-1);
    return `Reviewing ${coder ? '"' + coder.title + '"' : review.title}, ${dur(review.seconds)}`;
  }
  return busy(t) ? (t.events.at(-1) || 'Working') : t.you;
}
// passed is green; anything still being worked on or fixed breathes yellow
const look = l => l.state === 'passed' ? ['#3fa55f', 'Passed', ''] : l.state === 'stopped' ? ['#8b949e', 'Stopped', ''] :
  ['#f2a623', /fail/.test(l.state) ? 'Failed' : l.state[0].toUpperCase() + l.state.slice(1), 'breathe'];
// parallel workers as a git graph under the main line: each drops from Code and merges back up into Review
function branches(t) {
  const CODE = '25%', REVIEW = '50%', y = k => 14 + k * 24;
  const marks = ['#3fa55f', '#f2a623', '#8b949e'].map(c => `<marker id="up${c.slice(1)}" viewBox="0 0 10 10" refX="9"
    refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M1 9L5 1L9 9" transform="rotate(90 5 5)" fill="none"
    stroke="${c}" stroke-width="2"/></marker>`);
  const lines = [], labels = [];
  t.lanes.forEach((l, k) => {
    const [color, word, cls] = look(l), top = k ? y(k - 1) : 0, at = y(k);
    const more = price(l) + (l.rounds ? ` \u00b7 ${l.rounds} fix${l.rounds > 1 ? 'es' : ''}` : '');
    // the task title says what the agent does; a worker's own last line is often only about its last fix
    const said = l.title || l.summary || l.name;
    const short = said.length > 60 ? said.slice(0, 59) + '\u2026' : said;
    const tip = esc(`${l.name}: ${said}${l.summary && l.summary !== said ? '\nlast report: ' + l.summary : ''}\n${l.state} \u00b7 `) + (tokens(l.spent) || `$${l.cost.toFixed(4)}`) + esc(
                    l.rounds ? ` \u00b7 ${l.rounds} fix round${l.rounds > 1 ? 's' : ''}` : '');
    const seg = (x1, y1, x2, y2, end = '') =>
      `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}" stroke-width="2"${end}/>`;
    lines.push(`<g class="${cls}">${seg(CODE, top, CODE, at)}${seg(CODE, at, REVIEW, at)}` +
      `${seg(REVIEW, at, REVIEW, top + 2, ` marker-end="url(#up${color.slice(1)})"`)}</g>`);
    labels.push(`<div class="blabel name" style="top:${at - 15}px" title="${tip}">${esc(l.name)}</div>` +
      `<div class="blabel said" style="top:${at - 15}px" title="${tip}"><b style="color:${color}">${esc(word)}</b>` +
      `<span>${esc(short)}</span><i>${esc(more)}</i></div>`);
  });
  const height = y(t.lanes.length - 1) + 6;
  return `<div class="graph" style="height:${height}px"><svg class="branches" height="${height}"><defs>${marks.join('')}</defs>` +
    `${lines.join('')}</svg>${labels.join('')}</div>`;
}
function track(t) {
  return line(t) + (t.pipeline.stage !== null && t.lanes && t.lanes.length ? branches(t) : '');
}
function line(t) {
  const {stage, kind} = t.pipeline;
  if (stage === null) return `<div class="small">${busy(t) ? 'working' : 'no code work'}</div>`;
  return '<div class="track">' + STAGES.map((name, i) => (i ? `<span class="rail ${i <= stage ? 'done' : ''}"></span>` : '') +
    `<span class="dot ${i < stage ? 'done' : i === stage ? 'now ' + (t.urgent ? 'waiting' : kind) : ''}" title="${name}"></span>`).join('') + '</div>';
}
const row = t => `<div class="card line ${t.urgent ? 'urgent' : ''}" data-task="${esc(t.id)}">
  <div style="min-width:0"><b>${esc(t.title)}</b> <span class="small">${ago(t.last)}</span><div>${chips(t)}</div>
  <div class="doing">${esc(doing(t))}</div><div class="small">${sessusage(t).slice(3)}</div></div><div>${track(t)}</div></div>`;
function stuck(d) {
  if (!d.blocked.length) return '';
  return '<h2>Needs your answer</h2>' + d.blocked.map(b => `<div class="box answer"><b>${esc(b.title)}</b>
    <span class="small">stopped ${ago(b.when)}</span>
    ${b.questions.length ? '<ul>' + b.questions.map(q => `<li>${esc(q)}</li>`).join('') + '</ul>' : ''}
    <details data-id="why-${esc(b.id)}" ${open.get('why-' + b.id) ?? !b.questions.length ? 'open' : ''}>
      <summary class="small">Why it stopped</summary><div class="ask small">${esc(b.message)}</div></details>
    <textarea data-draft="${esc(b.id)}" placeholder="Your answer: the worker gets it with the findings above">${esc(drafts[b.id] || '')}</textarea>
    <button data-act="answer" data-id="${esc(b.id)}">Answer and continue</button></div>`).join('');
}
function list(d) {
  const match = d.tasks.filter(t => (!filter || tags(t).includes(filter)) && (!kindFilter || t.kinds.includes(kindFilter)));
  const active = match.filter(t => t.urgent || busy(t)).sort((a, b) => b.urgent - a.urgent);
  const idle = match.filter(t => !t.urgent && !busy(t));
  const only = [filter, kindFilter && (KINDS[kindFilter] || kindFilter)].filter(Boolean).map(esc).join(' + ');
  return stuck(d) + (only ? `<div class="small">Only ${only} <button data-tag="">show all</button></div>` : '') +
    `<div class="line" style="padding:8px 14px 2px"><span class="small">Session</span><div class="names">${STAGES.map(n => `<span>${n}</span>`).join('')}</div></div>` +
    (active.map(row).join('') || '<div class="small">Nothing is running or waiting on you.</div>') +
    (idle.length ? `<button id="idle">${showIdle ? 'Hide' : 'Show'} ${idle.length} idle sessions</button>` : '') +
    (showIdle ? `<div style="margin-top:8px">${idle.map(row).join('')}</div>` : '');
}
function full(t) {
  const reports = t.agents.filter(a => a.role === 'Reviews' && a.report);
  return `<button id="back">&larr; All sessions</button><h2>${esc(t.title)}</h2><div>${chips(t)}${links(t)}</div>
    <div class="box line" style="margin-top:10px"><div>${esc(doing(t))}</div><div><div class="names">${STAGES.map(n => `<span>${n}</span>`).join('')}</div>${track(t)}</div></div>
    ${t.queue ? `<div class="box"><b>Queue · round ${esc(String(t.queue.round))}</b> &nbsp; ${esc(t.queue.stage)}
      <div class="small">${esc(t.queue.detail)}</div>
      <details data-id="queue-scope" open><summary>Game plan · scope for this run</summary><ul>${(t.queue.features || []).map(f=>`<li>${esc(f)}</li>`).join('')}</ul></details>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">${t.queue.steps.map((s,i) =>
      `<span class="chip" style="${s===t.queue.stage?'border:1px solid #62d9ae;color:#62d9ae':''}">${i+1}. ${esc(s)}</span>`).join('')}</div></div>` : ''}
    ${t.action ? `<div class="box" style="border:2px solid #f2a623"><b>What you need to do</b><div class="ask">${esc(t.action.text || t.you)}</div>${t.action.links.map(u => link(u, u)).join('<br>')}</div>` : ''}
    <div class="box"><b>Session log</b><div class="small">${esc(t.model || '')} - ${t.agents.length} agents - $${t.cost.toFixed(2)} paid - ${k(t.tokens)} tokens out${sessusage(t)}</div>${skills(t.skills)}
      <pre data-log="session">${(logs[t.id] && logs[t.id].length ? logs[t.id] : t.events).map(esc).join('\n')}</pre></div>
    ${reports.length ? '<h2>Reviews</h2>' + reports.slice(-4).reverse().map(a => `<div class="box"><b>${esc(a.title)}</b> <span class="small">${esc(a.model)}</span><div class="ask">${esc(a.report)}</div></div>`).join('') : ''}
    ${fixbox(t)}
    <div class="cols">${['Coding', 'Reviews', 'Helpers'].map(n => column(t, n)).join('')}</div>${past(t)}`;
}
function fixbox(t) {
  const run = t.agents.filter(a => a.can_fix).at(-1);
  if (!run) return '';
  return `<div class="box"><b>Send fix notes</b> <span class="small">${esc(run.title)}</span>
    <textarea data-draft="fix-${esc(run.id)}" placeholder="What the worker got wrong and must fix">${esc(drafts['fix-' + run.id] || '')}</textarea>
    <button data-act="fix" data-id="${esc(run.id)}">Send fix notes</button></div>`;
}
function render(d) {
  const scrolled = {};   // a log stays where it was scrolled to; one at the bottom follows new lines
  document.querySelectorAll('pre[data-log]').forEach(p => {
    if (p.scrollHeight - p.scrollTop - p.clientHeight > 4) scrolled[p.dataset.log] = p.scrollTop; });
  money(d);
  showTools(d);
  document.getElementById('settings').textContent = d.settings_error || '';
  document.getElementById('newtask').innerHTML = newTask(d);
  document.getElementById('tasks').innerHTML = tasklist(d);
  const chosen = d.tasks.find(t => t.id && (t.id === location.hash.slice(1) || (t.grouped && t.agents.some(a => a.id === location.hash.slice(1)))));
  sum.textContent = `${d.tasks.filter(busy).length} working, ${d.tasks.filter(t => t.urgent).length} need you${d.blocked.length ? `, ${d.blocked.length} blocked` : ''} - $${d.today.toFixed(3)} OpenRouter today`;
  board.innerHTML = chosen ? full(chosen) : list(d);
  const redraw = () => render(JSON.parse(last));
  document.querySelectorAll('details').forEach(el => el.ontoggle = () => open.set(el.dataset.id, el.open));
  document.querySelectorAll('[data-period]').forEach(b => b.onclick = () => { period = b.dataset.period; redraw(); });
  document.querySelectorAll('.card').forEach(el => el.onclick = ev => {
    if (!ev.target.closest('a, button') && el.dataset.task) location.hash = el.dataset.task; });
  document.querySelectorAll('[data-tag]').forEach(b => b.onclick = () => {
    filter = b.dataset.tag || null; if (!filter) kindFilter = null; location.hash = ''; redraw(); });
  document.querySelectorAll('[data-kind]').forEach(b => b.onclick = ev => {
    ev.stopPropagation(); kindFilter = kindFilter === b.dataset.kind ? null : b.dataset.kind; location.hash = ''; redraw(); });
  document.querySelectorAll('[data-copy]').forEach(b => b.onclick = () => navigator.clipboard.writeText(b.dataset.copy));
  if (document.getElementById('idle')) document.getElementById('idle').onclick = () => { showIdle = !showIdle; redraw(); };
  if (document.getElementById('back')) document.getElementById('back').onclick = () => { location.hash = ''; };
  document.querySelectorAll('pre[data-log]').forEach(p => p.scrollTop = scrolled[p.dataset.log] ?? p.scrollHeight);
  document.querySelectorAll('.agent').forEach(el => el.onclick = async ev => {
    if (ev.target.closest('pre')) return;              // selecting or scrolling the log must not close it
    const {key, id} = el.dataset;
    if (shown.delete(key)) return redraw();
    shown.set(key, id);
    await fetchLog(id);
    redraw();
  });
  document.querySelectorAll('[data-draft]').forEach(el => el.oninput = () => drafts[el.dataset.draft] = el.value);
  document.querySelectorAll('button[data-act]').forEach(b => b.onclick = async ev => {
    ev.stopPropagation();
    const {act, id} = b.dataset, body = {};
    if (act === 'answer') {
      body.id = id;
      body.text = (drafts[id] || '').trim();
      if (!body.text) return alert('Write an answer first.');
    } else if (act === 'fix') {
      body.id = id;
      body.notes = (drafts['fix-' + id] || '').trim();
      if (!body.notes) return alert('Write the fix notes first.');
    } else if (act === 'new_task') {
      const form = b.closest('details');
      const val = k => form.querySelector(`[data-field="${k}"]`).value.trim();
      Object.assign(body, {repo: val('repo'), name: val('name'), title: val('title'), allowed: val('allowed'),
        checks: val('checks'), tier: val('tier'), type: val('type'), body: form.querySelector('[data-field="body"]').value});
      if (!body.name || !body.title || (body.type === 'development' && !body.allowed)) return alert('Give the task a file name, a title and the files it may change.');
    } else {
      body.id = id;
    }
    if (!confirm({rerun: 'Run this task again? It edits the same folder and paid models cost money.',
      answer: 'Send this answer and continue the task? The worker goes on in the same folder and paid models cost money.',
      retry: 'Queue this task again? It goes on in the same folder if it has one, and paid models cost money.',
      start: 'Start every task of this plan? The watcher picks them up and paid models cost money.',
      cancel: 'Cancel this task? The watcher will leave it alone.',
      open_pr: 'Push the branch and open a pull request?',
      fix: 'Start a worker with these fix notes? It edits the same folder and paid models cost money.',
      new_task: 'Create this task? The watcher picks it up and paid models cost money.'}[act]
      || 'Stop this worker?')) return;
    const res = await fetch('/api/' + act, {method: 'POST', headers: {'X-Token': '__TOKEN__'}, body: JSON.stringify(body)});
    if (res.status === 403) return location.reload();      // the board restarted and has a new token
    const out = await res.json();
    if (!out.ok) return alert(out.message);
    if (act === 'answer') delete drafts[id];
    if (act === 'fix') delete drafts['fix-' + id];
    if (act === 'new_task') Object.keys(drafts).filter(n => n.startsWith('new-')).forEach(n => delete drafts[n]);
  });
}
async function fetchLog(id) {
  logs[id] = await (await fetch('/api/log?id=' + encodeURIComponent(id))).json();
}
let drawn = '';
async function tick() {
  try {
    const text = await (await fetch('/api/state')).text();
    await Promise.all([...shown.values(), ...(location.hash ? [location.hash.slice(1)] : [])].map(fetchLog));
    const now = text + JSON.stringify(logs);
    // redrawing would close the tooltip being read
    // nor would it be kind to the answer or task being typed
    if (now !== drawn && tip.hidden && !document.activeElement?.matches('textarea, input, select')) { drawn = now; last = text; render(JSON.parse(text)); }
  } catch (e) { sum.textContent = 'dashboard server not reachable'; }
  setTimeout(tick, 2000);
}
// our own popup: a title attribute shows nothing in some embedded browser panes
onmousemove = ev => {
  if (ev.target.closest('#tip')) return;             // the pointer is on the popup, so it can be scrolled
  const row = ev.target.closest('tr.noted');
  if (!row) return void (tip.hidden = true);
  if (!tip.hidden && tip.textContent === row.dataset.tip) return;
  tip.textContent = row.dataset.tip;
  tip.hidden = false;
  const r = row.getBoundingClientRect();
  tip.style.left = Math.min(ev.clientX, innerWidth - tip.offsetWidth - 24) + 'px';
  tip.style.top = (r.bottom + tip.offsetHeight < innerHeight ? r.bottom : Math.max(0, r.top - tip.offsetHeight)) + 'px';
};
onhashchange = async () => {
  if (location.hash) await fetchLog(location.hash.slice(1));
  render(JSON.parse(last));
  scrollTo(0, 0);
};
tick();
</script>"""


def can_rerun(run, what):
    """Coding runs that ended badly, recorded with their task file. Reviews go through review.py instead."""
    return (what in ("failed", "stopped", "checks failed") and not is_review(run)
            and os.path.isfile(run.get("task") or "") and os.path.isdir(run["worktree"]))


def can_fix(run, what):
    """A finished coding run, recorded with its task file and folder, that can take the user's fix notes."""
    return (what in ("failed", "stopped", "checks failed", "done") and not is_review(run)
            and os.path.isfile(run.get("task") or "") and os.path.isdir(run["worktree"]))


def start_worker(run, notes=None):
    """Starts run_worker.py in the run's folder, as rerun and fix do; notes, when given, is the revision round."""
    cmd = [python_exe(), os.path.join(HERE, "run_worker.py"), "--worktree", run["worktree"], "--task", run["task"],
           "--tier", run["tier"]]
    cmd += ["--notes", notes] if notes else []
    cmd += [] if run.get("ponytail", True) else ["--no-ponytail"]
    env = dict(os.environ, AGENTOPS_SESSION_ID=run.get("session") or "")   # stays under the same session
    subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def command_line(pid):
    if os.name != "nt":
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                          capture_output=True, text=True, check=False,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout


def busy_folder(worktree, logs):
    return any(os.path.normcase(os.path.abspath(o["worktree"])) == os.path.normcase(os.path.abspath(worktree))
               and stage(o, time.time() - os.path.getmtime(path)) in LIVE_STAGES
               for path, o in ((p, parse(p)) for p in logs))


def python_exe():
    return re.sub(r"pythonw(\.exe)?$", r"python\1", sys.executable, flags=re.I)


def watcher_running():
    try:
        with open(os.path.join(HERE, "logs", "watch.lock"), encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    import loop                     # only here: it pulls in the whole pipeline
    return loop._pid_running(pid)


def answer(report_id, text):
    """Sends the user's answer to a blocked task: loop.py goes on in the same worktree with it as the worker's notes."""
    item = next((b for b in blocked_tasks() if b["id"] == report_id), None)
    if item is None:
        return False, "that task is not waiting for an answer"
    text = (text or "").strip()
    if not text:
        return False, "write an answer first"
    if len(text) > 8000:
        return False, "keep the answer under 8,000 characters"
    if busy_folder(item["worktree"], glob.glob(os.path.join(HERE, "logs", "*.jsonl"))):
        return False, "a worker is already running in that folder"
    notes = os.path.join(HERE, "logs", f"answer-{report_id}.md")
    try:
        with open(notes, "x", encoding="utf-8") as f:       # "x": a second click can't start a second loop
            f.write(f"# Why the task stopped\n\n{item['message']}\n\n"
                    f"# The user's answer: follow it\n\n{text}\n")
    except FileExistsError:
        return False, "already answered"
    try:
        tracked = bool(load_task(item["task"])["status"])
    except (OSError, UnicodeDecodeError, ValueError):
        tracked = False
    if tracked:                     # the watcher owns task files with a status: it starts the resumed loop
        set_status(item["task"], "todo", resume=notes, reason=None)
        return True, "queued: the watcher continues it" + ("" if watcher_running() else
                                                           " (no watcher is running: start python loop.py --watch)")
    subprocess.Popen([python_exe(), os.path.join(HERE, "loop.py"), "--repo", item["repo"], "--task", item["task"],
                      "--resume", "--notes", notes], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return True, "continuing with your answer"


def task_kinds():
    return ["development", *config.load()["task_types"]]


def new_task(repos, repo, name, title, allowed, checks, tier, body, kind="development"):
    """Writes a todo task file for the watcher: a repository named in `repos` only, a safe file name only,
    under that repository's tasks folder (created when missing). Returns (ok, message)."""
    entry = (repos or {}).get(repo)
    if entry is None:
        return False, "unknown repository"
    folder, root = entry["path"], entry["tasks"]
    if not os.path.isdir(folder):
        return False, "that repository folder is missing"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name or ""):
        return False, "the file name may only use letters, numbers, _ and -"
    path = os.path.join(root, name + ".md")
    if os.path.exists(path):
        return False, "a task with that name already exists"
    line = lambda v: " ".join(str(v or "").split())[:300]      # keeps one header line per field
    if kind not in task_kinds():
        return False, "unknown task type"
    if not line(title) or (kind == "development" and not line(allowed)):
        return False, "give the task a title and the files it may change"      # with no `allowed` it can never pass the gate
    if any("---" in line(v) for v in (title, allowed, checks, tier)):
        return False, "--- ends the header of a task file: leave it out of the title, files, checks and tier"
    try:
        os.makedirs(root, exist_ok=True)
        with open(path, "x", encoding="utf-8", newline="") as f:
            f.write("---\n" + "".join(
                f"{k}: {v}\n" for k, v in (("title", line(title)), ("type", "" if kind == "development" else kind),
                                           ("allowed", line(allowed)),
                                           ("checks", line(checks)), ("tier", line(tier) or "cheap"),
                                           ("status", "todo"), ("from", "dashboard")) if v)
                    + "---\n\n" + (body or "").strip() + "\n")
    except FileExistsError:
        return False, "a task with that name already exists"
    except OSError as exc:
        return False, f"could not write the task: {exc}"
    return True, "created " + name + ".md" + ("" if watcher_running() else
                                              " (no watcher is running: start python loop.py --watch)")


def act(action, run_id, text=None, **fields):
    """Stops or re-runs one worker run, answers a blocked task, or works the Tasks panel and New task form.
    Returns (ok, message). Ids are only compared against ids the server lists itself, never used as a path."""
    if action == "answer":
        return answer(run_id, text)
    if action in ("retry", "cancel", "start"):
        path = task_paths(config.load().get("repos")).get(run_id)
        if not path:
            return False, "no such task"
        status = load_task(path)["status"]
        if action == "retry":
            if status not in ("blocked", "cancelled"):
                return False, "only a blocked or cancelled task can be retried"
            set_status(path, "todo", reason=None)
            return True, "queued for the watcher" + ("" if watcher_running() else
                                                      " (no watcher is running: start python loop.py --watch)")
        if action == "start":
            count = plan.start(os.path.dirname(path)) if status == "planned" else 0
            if not count:
                return False, "only a planned task can be started"
            return True, f"{count} tasks queued for the watcher" + ("" if watcher_running() else
                                                                   " (no watcher is running: start python loop.py --watch)")
        if status not in ("todo", "planned"):
            return False, "only a planned or todo task can be cancelled"
        set_status(path, "cancelled")
        return True, "cancelled"
    if action == "new_task":
        return new_task(config.load().get("repos"), *(str(fields.get(k) or "") for k in
                        ("repo", "name", "title", "allowed", "checks", "tier", "body")),
                        kind=str(fields.get("type") or "development"))
    logs = {os.path.basename(p)[:-len(".jsonl")]: p for p in glob.glob(os.path.join(HERE, "logs", "*.jsonl"))}
    path = logs.get(run_id)
    if not path:
        return False, "no such run"
    run = parse(path)
    what = stage(run, time.time() - os.path.getmtime(path))
    if action == "open_pr":
        if not os.path.isfile(open_pr._marker(run["worktree"])):
            return False, "this run was not marked ready"
        try:
            return True, open_pr.open_pr(run["worktree"])
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            return False, f"no pull request: {exc}"
    if action == "fix":
        if not can_fix(run, what):
            return False, "that run can't take fix notes"
        notes = str(fields.get("notes") or "").strip()
        if not notes:
            return False, "write the fix notes first"
        if len(notes) > 8000:
            return False, "keep the notes under 8,000 characters"
        if busy_folder(run["worktree"], logs.values()):
            return False, "a worker is already running in that folder"
        notes_path = os.path.join(HERE, "logs", f"notes-{run_id}-{dt.datetime.now():%Y%m%d-%H%M%S}.md")
        with open(notes_path, "w", encoding="utf-8") as f:
            f.write(notes + "\n")
        start_worker(run, notes_path)
        return True, "started"
    if action == "stop":
        if what not in LIVE_STAGES or not run.get("pid"):
            return False, "that run is not running"
        if not re.search(r"(?:^|[\s\\/\"])(?:run_worker|ask|learn)\.py(?:[\s\"]|$)", command_line(run["pid"])):      # the number may belong to another program by now
            return False, "its process is already gone"
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(run["pid"]))], capture_output=True, check=False,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(int(run["pid"]), 15)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps({"type": "agentops_end", "status": "stopped"}) + "\n")
        return True, "stopped"
    if action == "rerun":
        if not can_rerun(run, what):
            return False, "that run can't be re-run"
        if busy_folder(run["worktree"], logs.values()):
            return False, "a worker is already running in that folder"
        start_worker(run, run.get("notes") if run.get("notes") and os.path.isfile(run["notes"]) else None)
        return True, "started"
    return False, "unknown action"


def new_alerts(tasks, seen):
    """(title, question) for each session that newly asks something. The approval guess is left out: a long
    command looks the same in the log, so it would alert falsely."""
    out = []
    for t in tasks:
        asking = t["urgent"] and t["you"].startswith("Answer")
        if asking and seen.get(t["id"]) != t["you"]:
            out.append((t["title"], t["you"]))
        seen[t["id"]] = t["you"] if asking else None
    return out


def notify(title, text):
    subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", TOAST],
                     env=dict(os.environ, AO_TITLE=title[:60], AO_TEXT=text[:200]),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def watch(every=5):
    seen, warned = {}, None
    first = state()
    new_alerts(first["tasks"], seen)      # what was already waiting at startup is not news
    stuck = {b["id"] for b in first["blocked"]}
    while True:
        time.sleep(every)
        try:
            data = state()
            for title, text in new_alerts(data["tasks"], seen):
                notify(title, text)
            for b in data["blocked"]:
                if b["id"] not in stuck:
                    stuck.add(b["id"])
                    notify("Needs your answer", b["title"] + (": " + b["questions"][0] if b["questions"] else ""))
            if data["today"] >= BUDGET and warned != dt.date.today():
                warned = dt.date.today()
                notify("agentops budget", f"OpenRouter spend today is ${data['today']:.2f}, limit ${BUDGET:.2f}")
        except Exception as e:              # a half-written file must not end the watching
            print(f"notifier: {e}", file=sys.stderr) if sys.stderr else None


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        # loopback only, and refuse other host names so a web page can't read the logs through DNS rebinding
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send_error(403)
        if self.path == "/":
            body, kind = PAGE.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8"
        elif self.path.startswith("/api/log?id="):
            agent_id = urllib.parse.unquote(self.path.split("=", 1)[1])
            body, kind = json.dumps(agent_log(agent_id)).encode(), "application/json"
        elif self.path == "/api/state":
            body, kind = json.dumps(state()).encode(), "application/json"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:                                      # read first: closing on unread data can cut the answer off
            raw = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 40000))
        except ValueError:
            return self.send_error(400)
        # another web page can neither read the token nor send this header without a preflight we never answer
        if (self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
                or not secrets.compare_digest(self.headers.get("X-Token", "").encode(), TOKEN.encode())):
            return self.send_error(403)
        try:
            data = json.loads(raw)
            text = data.get("text")
            fields = {k: data[k] for k in ("notes", "repo", "name", "title", "allowed", "checks", "tier", "type", "body")
                      if k in data}
            ok, message = act(self.path.removeprefix("/api/"), str(data.get("id", "")),
                              None if text is None else str(text), **fields)
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        body = json.dumps({"ok": ok, "message": message}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    PORT = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = os.name != "nt"    # on Windows it would let a second copy take the same port

    server = Server(("127.0.0.1", PORT), Handler)
    if sys.stdout:                               # pythonw (autostart) has none
        print(f"agentops dashboard: http://127.0.0.1:{PORT}")
    threading.Thread(target=watch, daemon=True).start()
    server.serve_forever()
