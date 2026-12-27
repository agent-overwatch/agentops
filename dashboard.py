"""Live view of worker runs (logs/*.jsonl) and Claude Code sessions and their subagents (~/.claude/projects):
python dashboard.py [port]  ->  http://127.0.0.1:8777"""
import datetime as dt
import glob
import gzip
import hashlib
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

import changes
import config
import decisions
import finder
import hosts
import mcp_tools
import open_pr
import own_servers
import plan
import projects
import settings
import timeline
import usage
from adapters import claude_code, opencode
from adapters.claude_code import TAILS, your_move
from adapters.common import describe, folder, readable
from taskfile import load_task, report_fields, set_status

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8777
BUDGET = config.load()["budget"]   # OpenRouter dollars per day, for when the settings file cannot be read
FOUND = {"when": 0, "items": [], "missing": []}      # the last scan for skills and documents; kept until the next one
SHOWN = 60                         # results of a search on the page
CACHE = {}   # log path -> ((mtime, size), run)
TOKEN = secrets.token_urlsafe(24)   # only the page this server sends out can stop or start workers
LIVE_STAGES = ("coding", "answering", "reviewing", "checks", "handing over")
SLACK = 300   # a worker started this soon after a parallel batch ends is drawn with it
LOOSE = "standalone-workers"    # the group for runs that no session started
BOARD_LOCK = threading.Lock()   # one change to logs/board.json at a time
LOCK = threading.Lock()   # the page and the notifier both read, and tail() keeps a position per file
# title and text arrive as environment variables, so nothing from a transcript is ever part of the script
TOAST = """Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$n = New-Object System.Windows.Forms.NotifyIcon
$n.Icon = [System.Drawing.SystemIcons]::Information
$n.Visible = $true
$n.ShowBalloonTip(10000, $env:AO_TITLE, $env:AO_TEXT, 'Info')
Start-Sleep -Seconds 10
$n.Dispose()"""


def board_path():
    return os.path.join(HERE, "logs", "board.json")


def read_board():
    """What the user put away: `closed` {session id: {title, when}} and `dismissed` {id of what waited: what it asked}."""
    try:
        with open(board_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    def table(name, kind):
        found = data.get(name) if isinstance(data, dict) else None
        return {k: v for k, v in found.items() if isinstance(v, kind)} if isinstance(found, dict) else {}

    return {"closed": table("closed", dict), "dismissed": table("dismissed", str), "seen": table("seen", str), "aside": table("aside", str)}


def save_board(board):
    os.makedirs(os.path.dirname(board_path()), exist_ok=True)
    with open(board_path() + ".new", "w", encoding="utf-8") as f:
        json.dump(board, f, indent=1)
    os.replace(board_path() + ".new", board_path())


def put_away(action, item):
    """close, reopen and seen (several ids with commas between them), dismiss or restore. It changes only what the page shows: nothing is stopped or deleted."""
    data = state()              # before the lock: only what the page lists now can be closed or dismissed
    with BOARD_LOCK:
        board = read_board()
        if action == "close":
            chosen = [t for t in data["tasks"] if t["id"] in item.split(",")]
            if not chosen:
                return False, "no such session"
            board["closed"].update({t["id"]: {"title": t["title"], "when": time.time()} for t in chosen})
            said = "closed"
        elif action == "reopen":
            if not [i for i in item.split(",") if board["closed"].pop(i, None)]:
                return False, "that session is not closed"
            said = "reopened"
        elif action == "seen":
            known = [i["id"] for i in data["decided"] if i["id"] in item.split(",")]
            if not known:
                return False, "that is not in the list any more"
            board["seen"].update(dict.fromkeys(known, ""))
            said = f"{len(known)} put away"
        elif action == "dismiss":
            waits = dict.fromkeys(data["timeline"]["asking"], "") | {t["id"]: t["asks"] for t in data["tasks"] if t["urgent"]}
            if item not in waits:
                return False, "nothing is waiting under that name"
            board["dismissed"][item] = waits[item]
            said = "dismissed"
        else:
            board["dismissed"] = {}
            said = f"{data['dismissed']} shown again"
        save_board(board)
    return True, said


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
                                             "ponytail", "given", "answer", "kind", "owner", "loop") if k in e})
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
        fields = report_fields(text)
        message = re.search(r"^- message: (.*?)\n- branch: ", text, re.S | re.M)
        if (fields.get("status") != "blocked" or not message or not os.path.isdir(fields.get("worktree", ""))
                or not os.path.isdir(fields.get("repo", "")) or not os.path.isfile(fields.get("task", ""))):
            continue
        try:
            task = load_task(fields["task"])
        except Exception:                   # noqa: BLE001 - a broken task file still shows, by its file name
            task = {"title": os.path.basename(fields["task"]), "status": "", "from": ""}
        if task["status"] not in ("", "blocked"):       # it went on since: running again, done or cancelled
            continue
        questions = re.findall(r"^[\s>*-]*QUESTION:\**\s*(.+)$", text, re.M)
        out.append({"id": rid, "title": task["title"], "session": task["from"], "message": message.group(1).strip()[:6000],
                    "questions": list(dict.fromkeys(q.strip() for q in questions))[:10],
                    "options": list(dict.fromkeys(o.strip() for o in re.findall(
                        r"^[\s>*-]*OPTION:\**\s*(.+)$", text, re.M)))[:4],
                    "repo": fields["repo"], "task": fields["task"], "worktree": fields["worktree"],
                    "when": os.path.getmtime(path)})
    return sorted(out, key=lambda b: b["when"], reverse=True)


def decided_for_user(seen, closed, hours=72):
    """What reviewers settled without asking, newest first: their DECIDED lines, and the questions of a change that passed as it
    is (no answer)."""
    out = {}
    paths = sorted(glob.glob(os.path.join(HERE, "logs", "loop-*.md")), key=os.path.getmtime, reverse=True)
    for path in paths:
        if time.time() - os.path.getmtime(path) > hours * 3600:
            break
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        fields, verdict = report_fields(text), text.partition("\n## Verdict\n")[2]
        verdict, _, made = verdict.partition("\n## Decided for the user\n")
        found = decisions.decided(made) + [(q, "") for q in decisions.questions(verdict) if fields.get("status") == "ready"]
        if not found or not os.path.isfile(fields.get("task", "")):
            continue
        try:
            task = load_task(fields["task"])
        except Exception:                   # noqa: BLE001 - a task file somebody broke since
            continue
        for question, answer in found:
            key = usage.task_key(fields["task"]), question
            item = hashlib.sha1("\n".join(key).encode()).hexdigest()[:16]
            if item not in seen and task["from"] not in closed:
                out.setdefault(key, {"id": item, "title": task["title"], "question": question, "answer": answer,
                                     "task": fields["task"], "when": os.path.getmtime(path)})
    return list(out.values())


def loop_reports(hours=72):
    """When each recent loop ended and how, oldest first: from then on a blocked or ready task waits for the user."""
    out = []
    for path in glob.glob(os.path.join(HERE, "logs", "loop-*.md")):
        when = os.path.getmtime(path)
        if time.time() - when > hours * 3600:
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            fields = dict(re.findall(r"^- (status|worktree): `?\**(.*?)\**`?$", f.read(), re.M))
        if fields.get("worktree"):
            out.append({"worktree": fields["worktree"], "status": fields.get("status", ""), "when": when})
    return sorted(out, key=lambda r: r["when"])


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


def stages(task):
    """The stages of a session's line, each with what it opens: the log of the latest agent there, the session's own log
    where Claude did it, or the pull request. [] for a session without code work."""
    now, kind = task["pipeline"]["stage"], task["pipeline"]["kind"]
    if now is None:
        return []
    last = {a["role"]: a.get("id") for a in sorted(task["agents"], key=lambda a: a["start"])}
    opens = [task["id"], last.get("Coding") or (task["id"] if task["coded"] else None),
             last.get("Reviews") or (task["id"] if now == 2 else None), last.get("Coding"), None]
    out = []
    for i, name in enumerate(("Plan", "Code", "Review", "Checks", "PR")):
        state = "done" if i < now or i == now and kind in ("idle", "pr") else "todo" if i > now else \
            "failed" if kind == "failed" else "live"
        if state == "done" and not opens[i] and name != "PR":
            state = "todo"              # the session went past it: nothing was reviewed or checked here
        out.append({"name": name, "state": state, "id": opens[i]})
    if task["prs"]:
        out[4]["url"] = task["prs"][-1]["url"]
    return out


def settle(lane, task_file):
    """A lane at rest ends as its task file says; the last run alone cannot tell that the final check passed."""
    if lane["live"]:
        return
    try:
        status = load_task(task_file)["status"]
    except (OSError, UnicodeDecodeError, ValueError):
        return
    lane["state"], lane["kind"] = {
        "done": ("done", "done"), "blocked": ("needs you", "waiting"), "cancelled": ("cancelled", "idle"),
        "todo": ("queued", "idle"), "running": ("working", "coding"), "diagnosing": ("working", "coding"),
    }.get(status, (lane["state"], lane["kind"]))
    if status == "done":                # the final check read the last fix, so no round is open any more
        for step in lane["steps"]:
            step["state"] = "done" if step["id"] else step["state"]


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
    """One lane per folder: the latest runs, with those that overlap them (give or take SLACK seconds), or every folder
    when `grouped`."""
    def detail(agent):
        role, state = agent["role"], agent["state"]
        if role == "Reviews":
            return 2, ("reviewing", "reviewing") if state == "reviewing" else ("idle", "reviewed")
        if state in ("coding", "answering", "handing over"):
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
        if "worktree" in a:                                      # a worker's run, not a subagent of the session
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
    if not clusters:
        return []

    def steps(coder, review):
        """Code, Review and Checks, or Answer and Review for a question, each with the run whose log shows it."""
        done, failed = coder and coder["state"], ("failed", "stopped")
        code = "todo" if not coder else "live" if done in ("coding", "answering", "handing over") else "failed" if done in failed else "done"
        check = {"passed": "done", "checks": "live", "checks failed": "failed"}.get(done, "todo")
        read = "todo" if not review or coder and coder["start"] > review["start"] else \
            "live" if review["state"] == "reviewing" else "failed" if review["state"] in failed else "done"
        asked = coder and coder["role"] == "Helpers"
        out = [{"name": "Answer" if asked else "Code", "state": code, "id": (coder or {}).get("id")},
               {"name": "Review", "state": read, "id": (review or {}).get("id")}]
        return out if asked else out + [{"name": "Checks", "state": check, "id": coder.get("id") if check != "todo" else None}]

    out = []
    for _, _, worktree, group in clusters[-1]:
        group.sort(key=lambda a: a["start"])
        last = group[-1]
        coders = [a for a in group if a["role"] == "Coding"] or [a for a in group if a["role"] == "Helpers"]
        last_coder = coders[-1] if coders else None
        reviews = [a for a in group if a["role"] == "Reviews"]
        stage, (kind, state) = detail(last)
        title = (last_coder or last).get("title") or ""
        if last_coder and last_coder["role"] == "Helpers":       # ask.py titles it "<type>: <question>"
            title = re.sub(r"^[\w-]+: ", "", title)
            state = last_coder["state"] if state == "reviewed" else state
        out.append({
            "name": (last_coder.get("task") if last_coder else "") or re.split(r"[\\/]", worktree)[-1],
            "model": (last_coder or last)["model"],
            "summary": (last_coder or last).get("summary") or "",
            "title": gist(title),
            "state": state, "stage": stage, "kind": kind, "steps": steps(last_coder, reviews[-1] if reviews else None),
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


WORK = {"planner": "Planning", "planner-helper": "Subagents", "coder": "Coding", "reviewer": "Review",
        "final": "Final review", "unblock": "Diagnosis"}       # usage roles in the order the work happens


def costs(records):
    """What each kind of work would cost at list price, also where a subscription covers it."""
    roles = sorted({r.get("role") or "" for r in records},
                   key=lambda role: (list(WORK).index(role) if role in WORK else len(WORK), role))
    return [{"name": WORK.get(role) or role.capitalize() or "Other",
             "list_label": usage.spent([r for r in records if (r.get("role") or "") == role])["list_label"]} for role in roles]


def add_claude(totals, t):
    row = totals.setdefault(t["model"], {"out": 0, "in": 0})
    row["out"] += sum(t["out"].values())
    row["in"] += sum(t["in"].values())


def agent_log(agent_id):
    """The last lines of one agent's log. The id is only compared, never used as a path."""
    for path in glob.glob(os.path.join(HERE, "logs", "*.jsonl")):
        if os.path.basename(path) == agent_id + ".jsonl":
            return parse(path, 5000)["events"]
    if agent_id in opencode.CACHE:
        return opencode.log(agent_id)
    with LOCK:
        return next((list(t["events"]) for path, t in TAILS.items()
                     if os.path.basename(path) == agent_id + ".jsonl"), [])


def agent_result(agent_id):
    """What the gate and the checks said about a worker's run, "" when it has none. The id is only compared."""
    for path in glob.glob(os.path.join(HERE, "logs", "*.result.md")):
        if os.path.basename(path) == agent_id + ".result.md":
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read().partition("\n## Gate")[2].partition("\n## Worker summary")[0]
            return re.sub(r"(?m)^## ", "", "Gate" + text).strip()[:8000] if text else ""
    return ""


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
        if folder not in plans and plan.is_plan(os.path.dirname(path)):
            plans[folder] = usage.spent(by_folder.get(folder, []))
        out.append({"repo": repo, "name": name, "spent": usage.spent(by_task.get(key, [])), "plan_spent": plans.get(folder),
                    "title": task["title"], "type": task["type"], "after": task["after"], "status": task["status"], "from": task["from"],
                    "reason": task["reason"], "result": task["result"] if _inside_logs(task["result"]) else "",
                    "path": path, "pull_request": task["pull_request"],
                    "plan": os.path.basename(folder) if folder in plans else "",
                    "mtime": when})         # the page groups "done today" by it
    return out


def state(hours=24):
    with LOCK:
        return read_state(hours)


def read_state(hours):
    now = time.time()
    board = read_board()
    closed, dismissed = board["closed"], board["dismissed"]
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
        key, title = batch or (LOOSE, "Workers with no Claude session recorded")
        if not batch and run["session"] not in tasks and (
                run["session"] in closed or LOOSE in closed and run["start"] <= closed[LOOSE].get("when", 0)):
            continue            # closing this group puts away the runs it had; later ones start a new one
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
        if batch or key == LOOSE and task is tasks.get(key):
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
            "end": now if live else max(st.st_mtime, run["start"]), "seconds": seconds, "tools": run["tools"], "usage": f"${run['cost']:.4f}",
            "spent": usage.spent(by_run.get(run["id"], [])), "task_file": task_file,
            "worktree": run["worktree"],
            "task": os.path.basename(task_file)[:-3] if task_file.endswith(".md") else "",
            "revision": bool(run["revision"]), "cost": run["cost"],
            "summary": gist(run["title"], "" if live else run["report"]),
            "handed": "folder " + re.split(r"[\\/]", run["worktree"])[-1], "returned": run["said"] if not live else "",
            "events": run["events"], "skills": run["skills"], "given": run["given"], "opened": run["opened"], "id": run["id"], "report": readable(run["report"]),
            "can_stop": live and bool(run.get("pid")), "can_rerun": can_rerun(run, what),
            "can_pr": bool(not task["prs"] and open_pr.waiting(run["worktree"]) and changes.open_here(run["worktree"])),
            "change": os.path.splitext(os.path.basename(open_pr._marker(run["worktree"])))[0],
            "can_fix": can_fix(run, what)})
    for key in closed:
        if key != LOOSE:
            tasks.pop(key, None)
    put = 0                                              # how much of what was dismissed would show otherwise
    for key, task in tasks.items():
        task["agents"].sort(key=lambda a: a["start"])
        busy = sum(a["state"] in ("working", *LIVE_STAGES) for a in task["agents"])
        t = task.pop("transcript")
        task["busy"] = busy
        task["start"] = t and t["start"]
        task["turn"] = t and (t.get("turn") or t["start"])       # OpenCode sessions do not date the last request
        task["kinds"] = sorted({a["kind"] for a in task["agents"] if a.get("kind")})   # Claude subagents have none
        task["handovers"] = handovers(task.pop("runs"), task.pop("edits"))
        calls = ([r for r in all_usage if r.get("session") == key]      # else: its workers' runs
                 or [r for a in task["agents"] for r in by_run.get(a.get("id"), [])])
        task["usage_total"], task["costs"] = usage.spent(calls), costs(calls)
        for a in task["agents"]:
            if "calls" in a:                             # a subagent: its tokens come from its transcript
                a["spent"] = usage.spent(usage.planner([{"harness": task["harness"], "usage": a.pop("calls")}]))
        names = {"app": "OpenCode", "agent": "OpenCode"} if task.get("harness") == "OpenCode" else {}
        task["urgent"], task["you"] = (your_move(t, task["state"] == "working", now - task["last"], busy, **names) if t
                                       else (False, "Nothing"))
        task["asks"] = hashlib.sha1((task["you"] + (t["say"] if t else "")).encode()).hexdigest()[:12] if task["urgent"] else ""
        if task["urgent"] and dismissed.get(key) == task["asks"]:
            task["urgent"], put = False, put + 1
        task["action"] = action_summary(t["say"]) if task["urgent"] else None
        task["pipeline"] = pipeline(task)
        task["stages"] = stages(dict(task, id=key))
        task["lanes"] = lanes(task["agents"], task.get("grouped", False))
        latest = {i for lane in task["lanes"] for i in lane["runs"]}
        task["earlier"] = [lane for lane in lanes(task["agents"], True) if not latest.intersection(lane["runs"])]
        for lane in task["lanes"] + task["earlier"]:     # by task, so the final verdict counts; by run, for older review records
            file, ids = lane.pop("task_file"), set(lane["runs"])
            settle(lane, file)
            file = usage.task_key(file)
            calls = [r for r in all_usage if file and usage.task_key(r.get("task")) == file
                     or r.get("run") and os.path.basename(r["run"]).removesuffix(".jsonl") in ids]
            lane["spent"], lane["costs"] = usage.spent(calls), costs(calls)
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
        budget = cfg.get("budget", BUDGET)
        repos, settings_error = cfg.get("repos"), "\n".join(cfg.get("warnings", []))
        types = ["development", *cfg.get("task_types", {})]
        mcp = mcp_tools.view(cfg)
    except Exception as e:              # noqa: BLE001 - a broken settings file must not blank the board
        repos, settings_error, mcp, types, budget = {}, str(e), [], ["development"], BUDGET
    try:
        shown = settings.view()
    except Exception as e:              # noqa: BLE001 - nor may a repository's own settings being wrong
        # a broken file raises the same message from both calls: show it once
        shown, settings_error = None, "\n".join(dict.fromkeys(filter(None, [settings_error, str(e)])))
    listed, blocked = [dict(v, id=k) for k, v in order], [b for b in blocked_tasks() if b["session"] not in closed]
    files = taskfiles(repos, all_usage)
    line = timeline.build(listed, [f for f in files if f["from"] not in closed], blocked, loop_reports(), now, dismissed)
    return {"tasks": listed, "dismissed": put + line["dismissed"],
            "closed": sorted(({"id": k, "title": str(c.get("title") or k), "when": c.get("when") or 0}
                              for k, c in closed.items()), key=lambda c: c["when"], reverse=True),
            "today": spent, "budget": budget, "workers": workers, "claude": claude, "usage": panels, "mcp": mcp,
            "decided": decided_for_user(board["seen"], closed), "blocked": [b for b in blocked if b["id"] not in dismissed], "taskfiles": files, "timeline": line,
            "settings_error": settings_error, "settings": shown, "repos": list(repos or {}),
            "types": types, "watcher": watcher_status()}


with open(os.path.join(HERE, "dashboard.html"), encoding="utf-8") as _page:
    PAGE = _page.read()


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


def _runs(pid, script, naming=""):
    """Whether this number still belongs to one of our own programs: it may be another program's by now. Never the watcher."""
    try:
        line = command_line(pid)
    except (OSError, ValueError, TypeError):
        return False
    return bool(re.search(rf"(?:^|[\s\\/\"])(?:{script})\.py(?:[\s\"]|$)", line)) and "--watch" not in line and naming in line


def _kill(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(pid))], capture_output=True, check=False,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.kill(int(pid), 15)
        except ProcessLookupError:                       # it ended together with the one before it
            pass


def stop_task(path, loop_pid, run_pid=None):
    """Ends the process that runs this task, and what it started, for good: the task file says so first, or the watcher
    would take the end for a failure and have it diagnosed and tried again. Its folder stays for Try again."""
    pids = [loop_pid] if path and loop_pid and _runs(loop_pid, "loop|ask", os.path.basename(path)) else []
    pids += [run_pid] if run_pid and _runs(run_pid, "run_worker|ask|learn") else []
    if not pids:
        return False, "its process is already gone"
    watched = {usage.task_key(p): p for p in task_paths(config.load().get("repos")).values()} if path else {}
    file = watched.get(usage.task_key(path)) if path else None       # one path can be written in several ways
    if file and load_task(file)["status"] in ("running", "diagnosing"):
        set_status(file, "cancelled", reason="you stopped it", pid=None, step=None)
    for pid in dict.fromkeys(pids):
        _kill(pid)
    return True, "stopped: nothing starts again unless you say Try again" if path else "stopped"


def busy_folder(worktree, logs):
    return any(os.path.normcase(os.path.abspath(o["worktree"])) == os.path.normcase(os.path.abspath(worktree))
               and stage(o, time.time() - os.path.getmtime(path)) in LIVE_STAGES
               for path, o in ((p, parse(p)) for p in logs))


def python_exe():
    return re.sub(r"pythonw(\.exe)?$", r"python\1", sys.executable, flags=re.I)


WATCH_TTL = 3          # seconds one look at the lock is reused: the page and the notifier ask often
_WATCH = [0.0, False]  # (when it was looked, whether the watcher ran)


def look_watcher():
    """Whether a watcher holds logs/watch.lock right now."""
    import loop                     # only here: it pulls in the whole pipeline
    return loop.watcher_alive(os.path.join(HERE, "logs", "watch.lock"))


def watcher_running():
    """Whether a watcher holds its lock right now: a fresh look, for what a request does after reading the state."""
    return look_watcher()


def watcher_status():
    """Whether the watcher runs, as reading the state sees it. One look at the lock serves every reading for a few
    seconds, also between the page and the watcher's own loop, so a refresh does not take the lock again nor make a
    starting watcher use up its three tries."""
    now = time.time()
    if now - _WATCH[0] >= WATCH_TTL:
        _WATCH[0], _WATCH[1] = now, look_watcher()
    return _WATCH[1]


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


def change_decision(item_id, text):
    """The user wants something else than what was decided: a small task of its own, which starts from that task's code."""
    seen = read_board()
    item = next((i for i in decided_for_user(seen["seen"], seen["closed"]) if i["id"] == item_id), None)
    text = (text or "").strip()
    if item is None:
        return False, "that is not in the list any more"
    if not text:
        return False, "write what it should be first"
    if len(text) > 8000:
        return False, "keep it under 8,000 characters"
    watched = {usage.task_key(p) for p in task_paths(config.load().get("repos")).values()}
    if usage.task_key(item["task"]) not in watched:
        return False, "the watcher does not look at that repository: add it in Settings first"
    ok, message = follow_up(item["task"], item["question"], f"An earlier task settled something by itself, and the user wants it different.\n\n"
                            f"The question: {item['question']}\nWhat was chosen: {item['answer'] or 'it was left as it was'}", text)
    if ok:
        with BOARD_LOCK:
            board = read_board()
            board["seen"][item_id] = ""
            save_board(board)
    return ok, message


def follow_up(task_file, title, background, text):
    """Writes a small task that starts from an earlier one's code, with the same files, checks and tier. Returns (ok, message)."""
    task, (folder, name) = load_task(task_file), os.path.split(task_file[:-len(".md")])
    line = lambda v: " ".join(v.replace("---", "-").split())
    header = {"title": line(f"Change: {title}")[:200], "allowed": ", ".join(task["allowed"]),
              "forbidden": ", ".join(task["forbidden"]), "checks": " | ".join(task["checks"]), "finish": " | ".join(task["finish"]),
              "tier": task["tier"], "base": task["base"], "after": name if task["status"] else "", "status": "todo", "from": "dashboard"}
    body = (f"{background}\n\n## What the user wants\n\n{text}\n\n"
            f"Change only what this needs, with its tests and documents.\n\n## The earlier task, for background\n\n{task['body']}\n")
    for n in range(1, 100):
        path = os.path.join(folder, f"{name}-change{'' if n == 1 else f'-{n}'}.md")
        try:
            with open(path, "x", encoding="utf-8", newline="") as f:
                f.write("---\n" + "".join(f"{k}: {v}\n" for k, v in header.items() if v) + "---\n\n" + body)
            break
        except FileExistsError:
            continue
    else:
        return False, "there are too many changes of that task already"
    return True, "created " + os.path.basename(path) + ("" if watcher_running() else
                                                        " (no watcher is running: start python loop.py --watch)")


def finished_change(action, item_id, text, value):
    """The Changes page: the ready changes of the repositories in the settings. An id is only compared with the ones listed."""
    repos = config.load().get("repos")
    items, aside = changes.listing(repos), read_board()["aside"]
    if action == "changes":
        return True, [dict({k: i[k] for k in ("id", "repo", "title", "branch", "into", "when", "stale", "pull_request", "can_pr")},
                           aside=i["id"] in aside) for i in items]
    item = next((i for i in items if i["id"] == item_id), None)
    if not item:
        return False, "that change is not in the list any more"
    if action == "read_change":
        return True, changes.view(item)
    if action == "merge_change":
        return True, changes.merge(dict(item, into=str(value or "")))
    if action == "change_pr":
        return True, open_pr.open_pr(item["worktree"])
    if action == "open_folder":
        changes.show_folder(item["worktree"])
        return True, "opened"
    if action == "aside":
        with BOARD_LOCK:
            board = read_board()
            if board["aside"].pop(item_id, None) is None:
                board["aside"][item_id] = item["title"]
            save_board(board)
        return True, "put aside" if item_id not in aside else "back in the list"
    if action == "fit_change":
        return fit_change(repos, item)
    text = (text or "").strip()                               # ask_change
    if not text or len(text) > 8000:
        return False, "keep it under 8,000 characters" if text else "write what should be different first"
    owner = task_of(repos, item)
    return follow_up(owner, item["title"], "An earlier task is finished, and the user wants something about it different.", text)


def task_of(repos, item):
    """The task file a finished change came from, when the watcher would start a task beside it."""
    owner = hosts.git(item["folder"], "config", "--get", f"branch.{item['branch']}.agentopsTask")
    if not owner or usage.task_key(owner) not in {usage.task_key(p) for p in task_paths(repos).values()}:
        raise ValueError("its task file is not in a folder the watcher looks at")
    return owner


def fit_change(repos, item):
    """A change that clashes with what was merged meanwhile: a joining task puts it on the branch as it is now."""
    found, owner = changes.view(item), task_of(repos, item)
    if not found["clashes"]:
        return False, "it fits already: merge it"
    task, path = load_task(owner), owner[:-len(".md")] + "-fit.md"
    if task["status"] != "done":
        return False, f"its task is {task['status'] or 'not started'}, not done"
    line = lambda v: " ".join(v.replace("---", "-").split())
    header = {"title": line(f"Fit into {item['into']}: {item['title']}")[:200], "type": "join",
              "allowed": ", ".join(dict.fromkeys([*task["allowed"], *(f["path"] for f in found["files"])])),
              "forbidden": ", ".join(task["forbidden"]), "checks": " | ".join(task["checks"]), "finish": " | ".join(task["finish"]),
              "tier": task["tier"], "base": item["into"], "after": os.path.basename(owner)[:-len(".md")], "status": "todo", "from": "dashboard"}
    try:
        with open(path, "x", encoding="utf-8", newline="") as f:
            f.write("---\n" + "".join(f"{k}: {v}\n" for k, v in header.items() if v) + "---\n\n"
                    f"{item['into']} changed since this change was made. Put both together, so that what each of them does still works.\n"
                    f"\n## The change\n\n{task['body']}\n")
    except FileExistsError:
        return False, f"{os.path.basename(path)} is there already: see All tasks"
    return True, "created " + os.path.basename(path)


CHANGES = ("changes", "read_change", "merge_change", "fit_change", "change_pr", "open_folder", "aside", "ask_change")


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


def library(action, path, text, fields):
    """The Skills page. Only what the last scan found can be read or used: a path from the page is just compared."""
    if action == "scan":
        got = finder.scan(config.load(""))
        FOUND.update(got, when=time.time())
    if action in ("scan", "search"):
        items, places, only = finder.search(FOUND["items"], (text or "")[:200]), {}, fields.get("value")
        place = lambda item: item["source"] if item["kind"] == "skill" else "Documents"
        for name in [place(i) for i in FOUND["items"]]:                # in the order of the scan, however the results are ranked
            places.setdefault(name, 0)
        for item in items:
            places[place(item)] += 1
        items = [i for i in items if not only or place(i) == only]
        return True, dict(FOUND, items=items[:SHOWN], fits=len(items), all=len(FOUND["items"]),
                          places=[[name, count] for name, count in places.items() if count])
    item = next((i for i in FOUND["items"] if i["path"] == path), None)
    if not item:
        return False, "that is not in the last scan: scan again"
    if action == "read_item":
        return True, {"text": finder.text(item)}
    return True, finder.use(item, str(fields.get("value") or ""), fields.get("repo") or None, fields.get("stamp"))


def look_folder(path):
    """What adding this folder would do, for the question before it."""
    found, repos = projects.look(path), config.load("")["repos"]
    same = lambda p: os.path.normcase(os.path.realpath(p)) == os.path.normcase(os.path.realpath(found["path"]))
    name, n = found["name"], 1
    while found["name"] in repos:
        found["name"], n = f"{name}-{n + 1}", n + 1
    todo = 0
    for file in glob.glob(os.path.join(glob.escape(found["path"]), "tasks", "**", "*.md"), recursive=True):
        try:
            todo += load_task(file)["status"] == "todo"
        except (OSError, UnicodeDecodeError, ValueError):
            continue
    return dict(found, todo=todo, known=next((n for n, r in repos.items() if same(r["path"])), ""))


def change_settings(action, name, fields):
    """The Settings page. settings.py decides what can be changed and checks it first."""
    stamp = fields.get("stamp")
    if action == "own_servers":
        used = config.load("")["mcp_servers"]
        return True, [dict(s, used=s["name"] in used) for s in own_servers.listing()]
    if action in ("use_server", "list_tools"):
        if action == "use_server":
            settings.use_server(name, str(fields.get("value") or ""), stamp)
        cfg = config.load("")
        if name not in cfg["mcp_servers"]:
            return False, "no such tool server"
        mcp_tools.refresh(cfg, only=name)
        found = next(s for s in mcp_tools.view(cfg) if s["name"] == name)
        return True, found["error"] or f"{name} has {len(found['tools'])} tools: switch on the ones it may use"
    if action == "drop_server":
        settings.drop_server(name, stamp)
        return True, f"{name} taken out"
    if action == "allow_tool":
        settings.allow_tool(name, str(fields.get("value") or ""), stamp)
        return True, "saved"
    if action == "pick_folder":
        return True, {"path": projects.pick(str(fields.get("value") or ""))}
    if action == "look_folder":
        return True, look_folder(str(fields.get("value") or ""))
    if action == "add_repo":
        settings.check_repo(name)                               # before git is set up for nothing
        found = projects.look(str(fields.get("value") or ""))
        if found["state"] != "ready":
            if fields.get("setup") is not True:
                return False, "that folder is not a git project with a commit yet"
            projects.setup(found["path"])
        settings.add_repo(name, found["path"], stamp)
        return True, f"{name} added"
    if action == "remove_repo":
        settings.remove_repo(name, stamp)
        return True, f"{name} removed from the settings"
    if "value" not in fields:
        return False, "nothing to save"
    settings.change(name, fields["value"], fields.get("repo") or None, stamp)
    return True, "saved"


def _done(path):
    try:
        return load_task(path)["status"] == "done"
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def act(action, run_id, text=None, **fields):
    """Stops or re-runs one worker run, answers a blocked task, or works the Tasks tab and its New task form.
    Returns (ok, message). Ids are only compared against ids the server lists itself, never used as a path."""
    if action in ("close", "reopen", "dismiss", "restore", "seen"):
        return put_away(action, run_id)
    if action == "change":
        return change_decision(run_id, text)
    if action in CHANGES:
        try:
            return finished_change(action, run_id, text, fields.get("value"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            return False, str(exc)
    if action in ("setting", "add_repo", "remove_repo", "pick_folder", "look_folder", "own_servers", "use_server", "drop_server", "list_tools",
                  "allow_tool", "scan", "search", "read_item", "use_item"):
        try:
            return (change_settings(action, run_id, fields) if action not in ("scan", "search", "read_item", "use_item")
                    else library(action, run_id, text, fields))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return False, str(exc).replace(f"{config.PATH}: ", "")
    if action == "answer":
        return answer(run_id, text)
    if action == "retry" and "," in run_id:              # one problem that stopped several tasks
        done = [act("retry", one)[0] for one in run_id.split(",")]
        return any(done), f"{sum(done)} of {len(done)} queued for the watcher"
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
            if status != "planned":
                return False, "only a planned task can be started"
            beside = os.path.dirname(path)
            if plan.is_plan(beside):
                count, waits = plan.start(beside), []
            else:                                        # tasks that only share a folder were never one plan
                set_status(path, "todo")
                count, waits = 1, [name for name in load_task(path)["after"] if not _done(os.path.join(beside, name + ".md"))]
            return True, (f"{count} task{'s' * (count != 1)} queued for the watcher"
                          + (f". It starts after {', '.join(waits)}, which you start yourself" if waits else "")
                          + ("" if watcher_running() else " (no watcher is running: start python loop.py --watch)"))
        if status == "running":
            return stop_task(path, load_task(path)["pid"])
        if status not in ("todo", "planned", "diagnosing"):          # a diagnosis sees the change when it is done
            return False, "only a planned, todo or running task can be cancelled"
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
        ok, message = stop_task(run.get("owner"), run.get("loop"), run["pid"])
        if not ok:
            return ok, message
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps({"type": "agentops_end", "status": "stopped"}) + "\n")
        return True, message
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


class Popups:
    """A question pops up at once, several at one time as one notification. A task that stopped without a question can wait: those
    are told together, at most once in half an hour. What already waited at the start is not news."""
    EVERY = 1800

    def __init__(self, data):
        self.sessions, self.told, self.held = {}, -self.EVERY, []
        new_alerts(data["tasks"], self.sessions)
        self.known = {r["hide"] for r in self._rows(data)}

    @staticmethod
    def _rows(data):
        rows = [*data["timeline"]["questions"], *(r for g in data["timeline"]["later"] for r in g["rows"])]
        return [r for r in rows if r["act"]["kind"] in ("answer", "retry")]

    def look(self, data, now):
        rows = self._rows(data)
        new = [r for r in rows if r["hide"] not in self.known]
        self.known.update(r["hide"] for r in new)
        asks = new_alerts(data["tasks"], self.sessions) + [
            (r["title"], r["act"]["questions"][0]) for r in new if r["act"].get("questions")]
        if len(asks) == 1:
            notify("A question for you", ": ".join(asks[0]))
        elif asks:
            notify(f"{len(asks)} questions for you", ", ".join(title for title, _ in asks))
        self.held += [r["hide"] for r in new if not r["act"].get("questions")]
        held = [r["title"] for r in rows if r["hide"] in self.held]
        if held and now - self.told >= self.EVERY:
            self.told, self.held = now, []
            notify("Stopped, no hurry", ", ".join(held) + ". Look when you have time.")


def notify(title, text):
    subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", TOAST],
                     env=dict(os.environ, AO_TITLE=title[:60], AO_TEXT=text[:200]),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class WatcherNotice:
    """Notifies once when the watcher goes from running to stopped. A dashboard that starts while it is already
    stopped says nothing, a restart takes a moment so two stopped looks in a row are needed, and after one notice
    nothing more is said until a look finds it running again."""
    def __init__(self):
        self.running = None     # None until the first look
        self.missed = 0

    def look(self, running):
        if running:
            self.running, self.missed = True, 0
        elif self.running:
            self.missed += 1
            if self.missed >= 2:
                self.running, self.missed = False, 0
                notify("Watcher stopped", "Queued tasks wait for a watcher: start python loop.py --watch.")


def watch(every=5):
    warned = None
    notice = WatcherNotice()
    first = state()
    notice.look(first["watcher"])         # what was already stopped at startup is not news
    popups = Popups(first)
    while True:
        time.sleep(every)
        try:
            data = state()
            notice.look(data["watcher"])
            popups.look(data, time.time())
            if data["today"] >= data["budget"] and warned != dt.date.today():
                warned = dt.date.today()
                notify("agentops budget", f"OpenRouter spend today is ${data['today']:.2f}, limit ${data['budget']:.2f}")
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
            body, kind = json.dumps({"lines": agent_log(agent_id), "result": agent_result(agent_id)}).encode(), "application/json"
        elif self.path == "/api/state":
            body, kind = json.dumps(state()).encode(), "application/json"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        if "gzip" in self.headers.get("Accept-Encoding", ""):        # the page asks every 2 seconds, also over a phone
            body = gzip.compress(body, 5)
            self.send_header("Content-Encoding", "gzip")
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
            fields = {k: data[k] for k in ("notes", "repo", "name", "title", "allowed", "checks", "tier", "type", "body",
                                                   "value", "stamp", "setup") if k in data}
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
