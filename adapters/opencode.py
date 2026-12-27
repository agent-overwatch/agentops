"""OpenCode sessions, read from its SQLite database. Only the session, message and part tables are queried: the
same file holds account tokens. The layout is OpenCode's own, so a release can change it."""
import json
import os
import re
import sqlite3

from hosts import may_open_pr, pr_links

from .claude_code import role, usage_entries
from .common import (CODING_COMMAND, ISSUE_COMMAND, LOG_LINES, describe, find_issue, issue_link, project,
                     readable)

DB = os.path.join(os.path.expanduser("~"), ".local", "share", "opencode", "opencode.db")
WAITING = os.path.join(os.path.expanduser("~"), ".agentops", "opencode-waiting.jsonl")   # written by our plugin
CACHE = {}   # session id -> ((newest part, newest message), summary)


def waiting():
    """Session ids with a permission request nobody has answered yet."""
    ids = set()
    try:
        with open(WAITING, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    (ids.add if e["waiting"] else ids.discard)(e["session"])
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:          # the plugin is not installed
        pass
    return ids


def summarize(db, row):
    """One session row plus its messages and parts, as the same summary the Claude Code adapter builds."""
    t = {"start": row["time_created"] / 1000, "model": None, "title": row["title"], "events": [], "tools": 0,
         "out": {}, "in": {}, "cache_read": {}, "cache_write": {}, "when": {}, "stop": None, "say": "", "asked": "", "prompts": [], "tool": "", "skills": [], "edits": [], "prs": {},
         "issue": None, "cwd": row["directory"], "reviewing": False, "coded": False, "cost": 0.0}
    roles = {}
    for message in db.execute("select id, time_created, data from message where session_id = ? order by time_created",
                              (row["id"],)):
        data = json.loads(message["data"])
        roles[message["id"]] = data.get("role")
        if data.get("role") != "assistant":
            t["stop"] = None
            continue
        if data.get("modelID"):
            t["model"] = f"{data.get('providerID')}/{data['modelID']}"
        tokens = data.get("tokens") or {}
        cache = tokens.get("cache") or {}
        t["out"][message["id"]] = tokens.get("output") or 0
        t["in"][message["id"]] = tokens.get("input") or 0
        t["cache_read"][message["id"]] = cache.get("read") or 0
        t["cache_write"][message["id"]] = cache.get("write") or 0
        t["when"][message["id"]] = message["time_created"] / 1000
        t["cost"] += data.get("cost") or 0
        t["stop"] = ("end_turn" if data.get("error") or data.get("finish") == "stop"
                     else "tool_use" if data.get("finish") else None)
    query = "select message_id, time_created, data from part where session_id = ? order by time_created, id"
    for part in db.execute(query, (row["id"],)):
        data = json.loads(part["data"])
        user = roles.get(part["message_id"]) == "user"
        if data.get("type") == "text" and data.get("text", "").strip():
            text = data["text"].strip()
            if user:
                t["asked"] = t["asked"] or " ".join(text.split())[:300]
                t["prompts"] = [*t["prompts"][-49:], text[:600]]
                t["issue"] = find_issue(text) or t["issue"]
            else:
                t["say"] = text
                t["events"].append("says: " + " ".join(text.split())[:200])
        elif data.get("type") == "tool":
            state = data.get("state") or {}
            inp, name = state.get("input") or {}, data.get("tool", "")
            command = str(inp.get("command", ""))
            t["tools"] += 1
            t["tool"] = name
            t["events"].append(describe(name, inp))
            if name in ("edit", "write") and inp.get("filePath"):
                t["edits"].append((part["time_created"] / 1000, inp["filePath"]))
            if name in ("edit", "write", "patch") or CODING_COMMAND.search(command):
                t["coded"] = True
            if name == "skill" and inp.get("name"):
                t["skills"] += [inp["name"]] if inp["name"] not in t["skills"] else []
            for number, rest in ISSUE_COMMAND.findall(command):
                named = re.search(r"(?:-R|--repo)[ =]([\w.-]+/[\w.-]+)", rest)
                t["issue"] = (named and named[1], number)
            if may_open_pr(command):
                t["prs"].update(pr_links(command, str(state.get("output", "")), t["cwd"]))
            if name == "question" and state.get("status") in ("pending", "running"):
                t["stop"], t["tool"] = "tool_use", "AskUserQuestion"      # your_move's word for it
                t["say"] = "\n".join(str(q.get("question", "")) for q in inp.get("questions") or [])
    del t["events"][:-LOG_LINES]
    return t


def read(db, row):
    newest = db.execute("select (select max(time_updated) from part where session_id = :id), "
                        "(select max(time_updated) from message where session_id = :id)", {"id": row["id"]}).fetchone()
    stamp = (newest[0] or 0, newest[1] or 0)
    if CACHE.get(row["id"], (None,))[0] != stamp:
        CACHE[row["id"]] = (stamp, summarize(db, row))
    return CACHE[row["id"]][1], max(*stamp, row["time_updated"]) / 1000


def usage(t):
    paid = f"${t['cost']:.4f}" if not str(t["model"]).startswith("github-copilot/") else "Copilot plan"
    return f"{sum(t['out'].values()):,} tokens out ({paid})"


def sessions(hours, now, skip=()):
    """Sessions touched in the last `hours`, in the board's task shape. `skip` holds our own workers' session ids:
    the board already shows those from their logs."""
    if not os.path.isfile(DB):
        return {}
    db = sqlite3.connect(f"file:{DB.replace(os.sep, '/')}?mode=ro", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        rows = [r for r in db.execute("select id, parent_id, title, directory, time_created, time_updated from session "
                                      "where time_updated > ?", ((now - hours * 3600) * 1000,))
                if r["id"] not in skip and r["parent_id"] not in skip]
        blocked, tasks = waiting(), {}
        for row in rows:
            if row["parent_id"]:
                continue
            t, last = read(db, row)
            if not t["model"]:
                continue
            agents, used = [], [t]
            for child in (r for r in rows if r["parent_id"] == row["id"]):
                a, seen = read(db, child)
                if not a["model"]:
                    continue
                used.append(a)
                what = "done" if a["stop"] == "end_turn" else "working" if now - seen < 90 else "stopped"
                agents.append({"role": role(a["title"]), "title": a["title"], "model": a["model"], "state": what,
                               "start": a["start"], "seconds": round((now if what == "working" else seen) - a["start"]),
                               "tools": a["tools"], "usage": usage(a), "handed": a["asked"],
                               "returned": a["say"][:300] if what == "done" else "", "events": a["events"][-8:],
                               "skills": a["skills"], "report": readable(a["say"])[:2000], "id": child["id"],
                               "calls": usage_entries(a, row["id"], "planner-helper")})
            if row["id"] in blocked:
                t = dict(t, stop="tool_use", tool="AskUserQuestion", say=t["say"] or "OpenCode is asking for permission")
            working = now - last < 90 and t["stop"] != "end_turn" and row["id"] not in blocked
            used_usage = []
            for i, u in enumerate(used):
                used_usage += usage_entries(u, row["id"], "planner" if i == 0 else "planner-helper")
            tasks[row["id"]] = {
                "cost": 0.0, "tokens": sum(sum(u["out"].values()) for u in used), "used": used, "runs": [],
                "usage": used_usage,
                "edits": [], "title": t["title"] or row["id"][:8], "model": t["model"], "agents": agents,
                "state": "working" if working else "waiting", "events": t["events"][-8:], "last": last,
                "skills": t["skills"], "harness": "OpenCode", "issue": issue_link(t), "final_review": False,
                "project": project(t["cwd"]), "transcript": t}
        return tasks
    finally:
        db.close()


def log(session_id):
    return list(CACHE[session_id][1]["events"]) if session_id in CACHE else []
