"""Claude Code sessions and their subagents, read from the transcripts in ~/.claude/projects."""
import datetime as dt
import glob
import json
import os
import re

from hosts import may_open_pr, pr_links

from .common import (CODING_COMMAND, ISSUE_COMMAND, LOG_LINES, describe, find_issue, issue_link, project,
                     readable)

CLAUDE = os.path.join(os.path.expanduser("~"), ".claude", "projects")
TAILS = {}   # transcript path -> parsed so far; transcripts grow large, so only new lines are read


def add_skills(t, names):
    t["skills"] += [n for n in names if n and n not in t["skills"] and n not in ("model", "clear", "compact", "autocompact", "config")]


def tail(path):
    """Feeds the new complete lines of a Claude Code transcript into its running summary."""
    t = TAILS.setdefault(path, {"offset": 0, "start": None, "model": None, "title": None, "events": [], "tools": 0,
                                "out": {}, "in": {}, "cache_read": {}, "cache_write": {}, "cache_write_1h": {}, "when": {}, "stop": None, "say": "",
                                "asked": "", "prompts": [], "tool": "", "skills": [], "edits": [], "prs": {}, "pending": {},
                                "issue": None, "cwd": None, "reviewing": False, "coded": False, "turn": None})
    with open(path, "rb") as f:
        f.seek(t["offset"])
        data = f.read()
    data = data[:data.rfind(b"\n") + 1]
    t["offset"] += len(data)
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        t["title"] = e.get("customTitle") or e.get("aiTitle") or t["title"]
        if e.get("type") == "pr-link" and str(e.get("prUrl")).startswith("https://github.com/"):
            repo = str(e.get("prRepository")).split("/")[-1]
            t["prs"][e["prUrl"]] = f"{repo}#{e.get('prNumber')}"
        if e.get("timestamp") and not t["start"]:
            t["start"] = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
        msg = e.get("message") or {}
        t["cwd"] = e.get("cwd") or t["cwd"]
        if e.get("type") == "user" and isinstance(msg.get("content"), str):
            t["issue"] = find_issue(msg["content"]) or t["issue"]
        attached = e.get("attachment") or {}
        if attached.get("type") == "invoked_skills":          # re-attached after a context summary
            add_skills(t, [s.get("name") for s in attached.get("skills") or []])
        if e.get("type") == "user" and isinstance(msg.get("content"), list):
            for block in msg["content"]:       # the output of a command that may have opened a pull request
                command = t["pending"].pop(block.get("tool_use_id"), None) if isinstance(block, dict) else None
                if command:
                    t["prs"].update(pr_links(command, str(block.get("content")).replace('\\"', '"'), t["cwd"]))
        if e.get("type") == "user":
            add_skills(t, re.findall(r"<command-name>/?([\w:-]+)</command-name>", msg.get("content"))
                       if isinstance(msg.get("content"), str) and "<command-message>" in msg["content"] else [])
            t["stop"] = None
            if isinstance(msg.get("content"), str) and not msg["content"].lstrip().startswith("<") and not e.get("isMeta"):
                t["prompts"] = [*t["prompts"][-49:], msg["content"][:600]]
                typed = not e.get("isCompactSummary")
            else:
                typed = (e.get("origin") or {}).get("kind") == "human" and not e.get("isMeta")   # the desktop app's way
            if typed and e.get("timestamp"):     # when the user last asked for something
                t["turn"] = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
            if not t["asked"] and isinstance(msg.get("content"), str):
                t["asked"] = " ".join(msg["content"].split())[:300]
        if e.get("type") != "assistant" or msg.get("model") == "<synthetic>":
            continue
        t["model"], t["stop"] = msg.get("model") or t["model"], msg.get("stop_reason")
        usage = msg.get("usage") or {}
        t["out"][msg.get("id")] = usage.get("output_tokens", 0)     # repeated per block, so keyed by message
        t["in"][msg.get("id")] = usage.get("input_tokens") or 0
        t["cache_read"][msg.get("id")] = usage.get("cache_read_input_tokens") or 0
        hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0     # these cost more
        t["cache_write"][msg.get("id")] = max((usage.get("cache_creation_input_tokens") or 0) - hour, 0)
        t["cache_write_1h"][msg.get("id")] = hour
        if e.get("timestamp"):      # dated per message, so a session spanning days is counted by day, not at its end
            t["when"][msg.get("id")] = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
        for block in msg.get("content") or []:
            if block.get("type") == "tool_use":
                t["tools"] += 1
                t["tool"] = block.get("name", "")
                edited = (block.get("input") or {}).get("file_path") if t["tool"] in ("Edit", "Write") else None
                if edited and e.get("timestamp"):
                    t["edits"].append((dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(),
                                       edited))
                command = str((block.get("input") or {}).get("command", ""))
                if may_open_pr(command) and block.get("id"):
                    t["pending"][block["id"]] = command
                for number, rest in ISSUE_COMMAND.findall(str((block.get("input") or {}).get("command", ""))):
                    named = re.search(r"(?:-R|--repo)[ =]([\w.-]+/[\w.-]+)", rest)
                    t["issue"] = (named and named[1], number)
                if t["tool"] in ("Edit", "Write"):
                    t["reviewing"], t["coded"] = False, True
                if CODING_COMMAND.search(str((block.get("input") or {}).get("command", ""))):
                    t["coded"] = True      # sessions that edit through the shell still count as coding
                if t["tool"] == "Skill" and "review" in str((block.get("input") or {}).get("skill")):
                    t["reviewing"] = True
                if t["tool"] == "AskUserQuestion":
                    asked = (block.get("input") or {}).get("questions") or []
                    t["say"] = "\n".join(str(q.get("question", "")) for q in asked)
                if t["tool"] == "Skill":
                    add_skills(t, [(block.get("input") or {}).get("skill")])
                if t["tool"] == "SubagentHandback":   # a subagent's report is this call, not a text block
                    t["say"] = next((v for v in (block.get("input") or {}).values() if isinstance(v, str)), "")
                t["events"].append(describe(block.get("name", ""), block.get("input") or {}))
            elif block.get("type") == "text" and block.get("text", "").strip():
                t["say"] = block["text"].strip()
                t["events"].append("says: " + " ".join(t["say"].split())[:200])
    del t["events"][:-LOG_LINES]
    return t


def your_move(t, working, silent, busy, app="the Claude app", agent="Claude"):
    """What the user has to do, judged from the end of the session's transcript. Returns (urgent, text)."""
    if t["stop"] == "tool_use" and t["tool"] in ("AskUserQuestion", "ExitPlanMode"):
        return True, f"Answer the question waiting in {app}"
    if working:
        return False, f"Nothing. {agent} is working"
    if t["stop"] == "end_turn":
        last = t["say"].strip().splitlines()[-1] if t["say"] else ""
        if last.rstrip("*_ ").endswith("?"):
            return True, "Answer: " + last[:200]
        if busy:
            return False, f"Nothing yet. {busy} agent(s) still running"
        return False, "Nothing pending. Ready for your next request"
    if silent > 1800:
        return False, "Nothing pending. This session stopped mid-task"
    if silent > 90:
        return True, f"Check {app}: it may be waiting for your approval"
    return False, f"Nothing. {agent} is working"


def role(title):
    low = title.lower()
    if "review" in low:
        return "Reviews"
    return "Coding" if re.search(r"\b(cod(e|ing)|implement|fix|build)\b", low) else "Helpers"


def usage_entries(u, session, role_name):
    """One usage record per message, dated at that message: a session spanning days is counted by day."""
    when = u.get("when") or {}
    out = []
    for mid in u["in"]:
        tokens = {"input": u["in"].get(mid, 0), "output": u["out"].get(mid, 0),
                  "cache_read": u["cache_read"].get(mid, 0), "cache_write": u["cache_write"].get(mid, 0)}
        hour = (u.get("cache_write_1h") or {}).get(mid)
        if hour:
            tokens["cache_write_1h"] = hour
        if any(tokens.values()):
            out.append({"role": role_name, "model": u["model"], "session": session,
                        "ts": when.get(mid), "tokens": tokens})
    return out


def reachable(path):
    """False for a file that is listed but cannot be opened: just deleted, or over Windows' 260-character path limit."""
    try:
        os.path.getmtime(path)
    except OSError:
        return False
    return True


def sessions(hours, now):
    tasks = {}
    for main in filter(reachable, glob.glob(os.path.join(CLAUDE, "*", "*.jsonl"))):
        session = main[:-len(".jsonl")]
        subs = list(filter(reachable, glob.glob(os.path.join(session, "subagents", "**", "agent-*.jsonl"), recursive=True)))
        if now - max(os.path.getmtime(p) for p in [main, *subs]) > hours * 3600:
            continue
        t, silent = tail(main), now - os.path.getmtime(main)
        if not t["start"] or not t["model"]:
            continue
        agents = []
        for path in subs:
            a, mtime = tail(path), os.path.getmtime(path)
            if now - mtime > hours * 3600 or not a["start"] or not a["model"]:
                continue
            try:
                with open(path[:-len(".jsonl")] + ".meta.json", encoding="utf-8") as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                meta = {}
            if meta.get("finished") or a["stop"] == "end_turn":
                what = "done"
            else:
                what = "working" if now - mtime < 90 else "stopped"
            title = meta.get("description") or "subagent"
            agents.append({"role": role(title), "title": title, "model": a["model"], "state": what,
                           "start": a["start"], "seconds": round((now if what == "working" else mtime) - a["start"]),
                           "tools": a["tools"], "usage": f"{sum(a['out'].values()):,} tokens out (Claude plan)",
                           "handed": a["asked"], "returned": a["say"][:300] if what == "done" else "",
                           "events": a["events"][-8:], "skills": a["skills"], "report": readable(a["say"])[:2000],
                           "calls": usage_entries(a, os.path.basename(session), "planner-helper"),
                           "id": os.path.basename(path)[:-len(".jsonl")]})
        working = silent < 90 and t["stop"] != "end_turn"
        used = [t, *(tail(p) for p in subs)]
        usage = []
        for i, u in enumerate(used):
            usage += usage_entries(u, os.path.basename(session), "planner" if i == 0 else "planner-helper")
        tasks[os.path.basename(session)] = {
            "cost": 0.0, "tokens": sum(sum(u["out"].values()) for u in used), "used": used, "runs": [], "edits": [],
            "usage": usage,
            "title": t["title"] or os.path.basename(session)[:8], "model": t["model"], "agents": agents,
            "state": "working" if working else "waiting", "events": t["events"][-8:], "last": now - silent, "skills": t["skills"],
            "harness": "Claude Code", "issue": issue_link(t), "final_review": t["reviewing"],
            "project": project(t["cwd"]), "transcript": t}
    return tasks
