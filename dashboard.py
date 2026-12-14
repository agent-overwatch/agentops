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
from adapters import claude_code, opencode
from adapters.claude_code import TAILS, your_move
from adapters.common import LOG_LINES, describe, folder, readable

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8777
BUDGET = float(os.environ.get("AGENTOPS_DAILY_BUDGET") or config.load()["budget"])   # OpenRouter dollars per day
CACHE = {}   # log path -> ((mtime, size), run)
TOKEN = secrets.token_urlsafe(24)   # only the page this server sends out can stop or start workers
LIVE_STAGES = ("coding", "answering", "reviewing", "checks", "handing over")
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
                                             "ponytail", "given", "answer") if k in e})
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
    return run


def is_review(run):
    """An answering run's title holds the user's own words, so only the reviewer's fixed prefix counts there."""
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


def state(hours=24):
    with LOCK:
        return read_state(hours)


def read_state(hours):
    now = time.time()
    runs = []
    for path in glob.glob(os.path.join(HERE, "logs", "*.jsonl")):
        st = os.stat(path)
        if now - st.st_mtime > hours * 3600:
            continue
        key = (st.st_mtime, st.st_size)
        if CACHE.get(path, (None,))[0] != key:
            CACHE[path] = (key, parse(path))
        runs.append((st, CACHE[path][1]))
    tasks = claude_code.sessions(hours, now)
    try:
        tasks.update(opencode.sessions(hours, now, {i for _, run in runs for i in run["opencode"]}))
    except (opencode.sqlite3.Error, ValueError) as e:       # a changed or locked database must not blank the board
        print(f"opencode: {e}", file=sys.stderr) if sys.stderr else None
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
        task = tasks.get(run["session"]) or tasks.setdefault("", {
            "title": "Workers with no Claude session recorded", "model": None, "agents": [], "state": "waiting",
            "events": [], "last": 0, "skills": [], "prs": [], "harness": "", "issue": None, "final_review": False, "project": "", "coded": False, "transcript": None, "cost": 0.0, "tokens": 0, "used": [], "runs": [], "edits": []})
        task["runs"].append(run)
        task["cost"] += run["cost"]
        task["last"] = max(task["last"], st.st_mtime)
        seconds = run["seconds"] if run["seconds"] is not None else round((now if live else st.st_mtime) - run["start"])
        task["agents"].append({
            "role": "Reviews" if is_review(run) else "Helpers" if run.get("answer") else "Coding", "title": run["title"],
            "model": " \u2192 ".join(m["name"] for m in run["models"]), "state": what, "start": run["start"],
            "seconds": seconds, "tools": run["tools"], "usage": f"${run['cost']:.4f}",
            "handed": "folder " + re.split(r"[\\/]", run["worktree"])[-1], "returned": run["said"] if not live else "",
            "events": run["events"], "skills": run["skills"], "given": run["given"], "opened": run["opened"], "id": run["id"], "report": readable(run["report"]),
            "can_stop": live and bool(run.get("pid")), "can_rerun": can_rerun(run, what)})
    for task in tasks.values():
        task["agents"].sort(key=lambda a: a["start"])
        busy = sum(a["state"] in ("working", *LIVE_STAGES) for a in task["agents"])
        t = task.pop("transcript")
        task["busy"] = busy
        task["handovers"] = handovers(task.pop("runs"), task.pop("edits"))
        names = {"app": "OpenCode", "agent": "OpenCode"} if task.get("harness") == "OpenCode" else {}
        task["urgent"], task["you"] = (your_move(t, task["state"] == "working", now - task["last"], busy, **names) if t
                                       else (False, "Nothing"))
        task["action"] = action_summary(t["say"]) if task["urgent"] else None
        task["pipeline"] = pipeline(task)
    order = sorted(tasks.items(), key=lambda kv: (kv[0] != "", kv[1]["state"] == "working" or kv[1]["busy"] > 0, kv[1]["last"]),
                   reverse=True)
    try:
        mcp = mcp_tools.view(config.load())
    except Exception:                       # a settings file that cannot be read must not blank the board
        mcp = []
    return {"tasks": [dict(v, id=k) for k, v in order], "today": spent, "budget": BUDGET, "workers": workers,
            "claude": claude, "mcp": mcp}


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
</style><h1>agentops <span id="sum" class="dim"></span></h1><div id="costs"></div><div id="tools"></div><div id="board"></div><div id="tip" hidden></div>
<script>
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const LIVE = ['working','coding','answering','reviewing','checks','handing over'];
const STAGES = ['Plan', 'Code', 'Review', 'Checks', 'PR'];
const dur = s => s < 60 ? s + 's' : s < 3600 ? Math.floor(s / 60) + 'm ' + s % 60 + 's' : Math.floor(s / 3600) + 'h';
const open = new Map(), shown = new Map(), logs = {};   // shown: card key -> agent id
let filter = null, showIdle = false, last = '';
const skills = list => `<div class="small">skills: ${list === null ? 'not recorded' : list.length ?
  list.map(s => `<span class="skill">${esc(s)}</span>`).join('') : 'none loaded'}</div>`;
const used = a => !(a.given || []).length ? '' : `<div class="small">given: ${a.given.map(esc).join(', ')}${
  a.given.some(g => g.startsWith('knowledge base ')) ?
  '<br>opened: ' + (a.opened.length ? a.opened.map(esc).join(', ') : 'no documents from the knowledge base') : ''}</div>`;
function box(a, key) {
  const live = LIVE.includes(a.state);
  return `<div class="box agent ${live ? 'live' : ''}" data-key="${esc(key)}" data-id="${esc(a.id)}"><b>${esc(a.title)}</b>
    <span class="tag ${a.state.replace(' ', '')}">${esc(a.state)}</span>
    <div class="small">${esc(a.model)} - ${dur(a.seconds)} - ${a.tools} tool calls - ${esc(a.usage)}</div>
    ${skills(a.skills)}${used(a)}
    ${a.handed ? `<div class="small">&#8595; handed: ${esc(a.handed.slice(0, 90))}</div>` : ''}
    ${a.returned ? `<div class="small">&#8593; returned: ${esc(a.returned.slice(0, 110))}</div>` : ''}
    ${live && a.events.length ? `<div class="small">now: ${esc(a.events.at(-1).slice(0, 90))}</div>` : ''}
    ${a.can_stop ? `<button data-act="stop" data-id="${esc(a.id)}">Stop</button>` : ''}
    ${a.can_rerun ? `<button data-act="rerun" data-id="${esc(a.id)}">Re-run</button>` : ''}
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
function money(d) {
  const share = d.today / d.budget, cls = share >= 1 ? 'over' : share >= 0.8 ? 'near' : 'dim';
  const rows = (obj, cells) => Object.entries(obj).map(([name, v]) => `<tr><td>${esc(name)}</td>${cells(v)}</tr>`).join('');
  const isOpen = open.get('costs') ?? false;
  costs.innerHTML = `<details data-id="costs" ${isOpen ? 'open' : ''}><summary>Costs
    <span class="${cls}">$${d.today.toFixed(2)} of $${d.budget.toFixed(2)} OpenRouter today${share >= 1 ?
      ' - over budget' : share >= 0.8 ? ' - close to the limit' : ''}</span></summary>
    <table><tr><th>Worker model (today)</th><th>Runs</th><th>Cost</th></tr>${rows(d.workers,
      v => `<td>${v.runs}</td><td>$${v.cost.toFixed(4)}</td>`)}</table>
    <table><tr><th>Model (sessions on this board)</th><th>Tokens out</th><th>Tokens in, incl. cache</th></tr>${rows(
      d.claude, v => `<td>${k(v.out)}</td><td>${k(v.in)}</td>`)}</table></details>`;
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
const chips = t => (t.id ? `<button class="chip" data-copy="${esc(t.id)}" title="Copy session ID">${esc(t.id.slice(0, 4))}</button>` : '') +
  (t.harness ? `<span class="chip">${esc(t.harness)}</span>` : '') +
  tags(t).map(g => `<button class="chip" data-tag="${esc(g)}">${esc(g)}</button>`).join('');
const ago = t => t ? dur(Math.max(0, Math.round(Date.now() / 1000 - t))) + ' ago' : '';
function doing(t) {
  if (t.urgent) return 'Needs you: ' + t.you.replace(/^Answer: /, '');
  const review = t.agents.filter(a => a.role === 'Reviews' && LIVE.includes(a.state)).at(-1);
  if (review) {
    const coder = t.agents.filter(a => a.role === 'Coding' && a.handed === review.handed).at(-1);
    return `Reviewing ${coder ? '"' + coder.title + '"' : review.title}, ${dur(review.seconds)}`;
  }
  return busy(t) ? (t.events.at(-1) || 'Working') : t.you;
}
function track(t) {
  const {stage, kind} = t.pipeline;
  if (stage === null) return `<div class="small">${busy(t) ? 'working' : 'no code work'}</div>`;
  return '<div class="track">' + STAGES.map((name, i) => (i ? `<span class="rail ${i <= stage ? 'done' : ''}"></span>` : '') +
    `<span class="dot ${i < stage ? 'done' : i === stage ? 'now ' + (t.urgent ? 'waiting' : kind) : ''}" title="${name}"></span>`).join('') + '</div>';
}
const row = t => `<div class="card line ${t.urgent ? 'urgent' : ''}" data-task="${esc(t.id)}">
  <div style="min-width:0"><b>${esc(t.title)}</b> <span class="small">${ago(t.last)}</span><div>${chips(t)}</div>
  <div class="doing">${esc(doing(t))}</div></div><div>${track(t)}</div></div>`;
function list(d) {
  const match = d.tasks.filter(t => !filter || tags(t).includes(filter));
  const active = match.filter(t => t.urgent || busy(t)).sort((a, b) => b.urgent - a.urgent);
  const idle = match.filter(t => !t.urgent && !busy(t));
  return (filter ? `<div class="small">Only ${esc(filter)} <button data-tag="">show all</button></div>` : '') +
    `<div class="line" style="padding:8px 14px 2px"><span class="small">Session</span><div class="names">${STAGES.map(n => `<span>${n}</span>`).join('')}</div></div>` +
    (active.map(row).join('') || '<div class="small">Nothing is running or waiting on you.</div>') +
    (idle.length ? `<button id="idle">${showIdle ? 'Hide' : 'Show'} ${idle.length} idle sessions</button>` : '') +
    (showIdle ? `<div style="margin-top:8px">${idle.map(row).join('')}</div>` : '');
}
function full(t) {
  const reports = t.agents.filter(a => a.role === 'Reviews' && a.report);
  return `<button id="back">&larr; All sessions</button><h2>${esc(t.title)}</h2><div>${chips(t)}${links(t)}</div>
    <div class="box line" style="margin-top:10px"><div>${esc(doing(t))}</div><div><div class="names">${STAGES.map(n => `<span>${n}</span>`).join('')}</div>${track(t)}</div></div>
    ${t.action ? `<div class="box" style="border:2px solid #f2a623"><b>What you need to do</b><div class="ask">${esc(t.action.text || t.you)}</div>${t.action.links.map(u => link(u, u)).join('<br>')}</div>` : ''}
    <div class="box"><b>Session log</b><div class="small">${esc(t.model || '')} - ${t.agents.length} agents - $${t.cost.toFixed(2)} - ${k(t.tokens)} tokens out</div>${skills(t.skills)}
      <pre data-log="session">${(logs[t.id] && logs[t.id].length ? logs[t.id] : t.events).map(esc).join('\n')}</pre></div>
    ${reports.length ? '<h2>Reviews</h2>' + reports.slice(-4).reverse().map(a => `<div class="box"><b>${esc(a.title)}</b> <span class="small">${esc(a.model)}</span><div class="ask">${esc(a.report)}</div></div>`).join('') : ''}
    <div class="cols">${['Coding', 'Reviews', 'Helpers'].map(n => column(t, n)).join('')}</div>${past(t)}`;
}
function render(d) {
  const scrolled = {};   // a log stays where it was scrolled to; one at the bottom follows new lines
  document.querySelectorAll('pre[data-log]').forEach(p => {
    if (p.scrollHeight - p.scrollTop - p.clientHeight > 4) scrolled[p.dataset.log] = p.scrollTop; });
  money(d);
  showTools(d);
  const chosen = d.tasks.find(t => t.id && t.id === location.hash.slice(1));
  sum.textContent = `${d.tasks.filter(busy).length} working, ${d.tasks.filter(t => t.urgent).length} need you - $${d.today.toFixed(3)} OpenRouter today`;
  board.innerHTML = chosen ? full(chosen) : list(d);
  const redraw = () => render(JSON.parse(last));
  document.querySelectorAll('details').forEach(el => el.ontoggle = () => open.set(el.dataset.id, el.open));
  document.querySelectorAll('.card').forEach(el => el.onclick = ev => {
    if (!ev.target.closest('a, button') && el.dataset.task) location.hash = el.dataset.task; });
  document.querySelectorAll('[data-tag]').forEach(b => b.onclick = () => {
    filter = b.dataset.tag || null; location.hash = ''; redraw(); });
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
  document.querySelectorAll('button[data-act]').forEach(b => b.onclick = async ev => {
    ev.stopPropagation();
    const rerun = b.dataset.act === 'rerun';
    if (!confirm(rerun ? 'Run this task again? It edits the same folder and paid models cost money.' :
      'Stop this worker?')) return;
    const res = await fetch('/api/' + b.dataset.act, {method: 'POST', headers: {'X-Token': '__TOKEN__'},
      body: JSON.stringify({id: b.dataset.id})});
    if (res.status === 403) return location.reload();      // the board restarted and has a new token
    const out = await res.json();
    if (!out.ok) alert(out.message);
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
    if (now !== drawn && tip.hidden) { drawn = now; last = text; render(JSON.parse(text)); }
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


def command_line(pid):
    if os.name != "nt":
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                          capture_output=True, text=True, check=False,
                          creationflags=subprocess.CREATE_NO_WINDOW).stdout


def act(action, run_id):
    """Stops or re-runs one worker run. Returns (ok, message). The id is only compared, never used as a path."""
    logs = {os.path.basename(p)[:-len(".jsonl")]: p for p in glob.glob(os.path.join(HERE, "logs", "*.jsonl"))}
    path = logs.get(run_id)
    if not path:
        return False, "no such run"
    run = parse(path)
    what = stage(run, time.time() - os.path.getmtime(path))
    if action == "stop":
        if what not in LIVE_STAGES or not run.get("pid"):
            return False, "that run is not running"
        if not re.search(r"(?:^|[\s\\/\"])(?:run_worker|ask)\.py(?:[\s\"]|$)", command_line(run["pid"])):      # the number may belong to another program by now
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
        for other in logs.values():
            o = parse(other)
            if o["worktree"] == run["worktree"] and stage(o, time.time() - os.path.getmtime(other)) in LIVE_STAGES:
                return False, "a worker is already running in that folder"
        python = re.sub(r"pythonw(\.exe)?$", r"python\1", sys.executable, flags=re.I)
        cmd = [python, os.path.join(HERE, "run_worker.py"), "--worktree", run["worktree"], "--task", run["task"],
               "--tier", run["tier"]]
        cmd += ["--notes", run["notes"]] if run.get("notes") and os.path.isfile(run["notes"]) else []
        cmd += [] if run.get("ponytail", True) else ["--no-ponytail"]
        env = dict(os.environ, AGENTOPS_SESSION_ID=run.get("session") or "")   # stays under the same session
        subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
    new_alerts(state()["tasks"], seen)      # what was already waiting at startup is not news
    while True:
        time.sleep(every)
        try:
            data = state()
            for title, text in new_alerts(data["tasks"], seen):
                notify(title, text)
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
        # another web page can neither read the token nor send this header without a preflight we never answer
        if (self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
                or not secrets.compare_digest(self.headers.get("X-Token", "").encode(), TOKEN.encode())):
            return self.send_error(403)
        try:
            run_id = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1000)))["id"]
            ok, message = act(self.path.removeprefix("/api/"), str(run_id))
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
