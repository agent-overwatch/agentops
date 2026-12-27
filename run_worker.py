"""Run a cheap/free coding model (OpenCode by default; also Claude Code or Codex) on one task inside a git worktree.

    python run_worker.py --worktree C:/path/to/worktree --task tasks/x.md [--tier free] [--notes review.md]
                         [--timeout 2400]

What it does:
  1. puts the permission policy (templates/opencode.json) into the worktree and hides it and .agentops/ from git
  2. copies the task (and review notes, for a revision round) to <worktree>/.agentops/
  3. runs the tier's first model headless in its harness (harness.py); on a stall (no progress for --stall seconds),
     a rate limit or a provider error it moves to the next model in the tier
  4. logs every event to logs/<task>-<time>.jsonl and prints tokens, cost and duration
  5. runs gate.py (scope, secrets, the task's checks) and prints the result
  6. writes logs/<task>-<time>.result.md: status, worker summary, gate, checks, cost; the readable record of the run
Programs the worker or a check left running are stopped at the end and named in the result (leftovers.py).
The worker never commits or pushes; loop.py reviews the diff and decides.
With --tier review (review.py starts it so) the run can only read, there is no gate, and its answer becomes
<worktree>/.agentops/REVIEW.md when it is a review. Otherwise the next model is asked.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import config
import extras
import gate
import harness
import leftovers
import usage
from taskfile import load_task, new_log, session_id

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = config.load()
RULES = """You are a coding worker on a team. Someone else wrote the task, and a reviewer will read your diff.

Rules:
- Read .agentops/task.md first and follow it exactly. If .agentops/review.md exists, it lists problems from the
  last review: fix every one of them.
- Only change files the task allows. Never touch git (no commit, push, checkout, reset) - the reviewer does that.
- Never read, print or write secrets, .env files or anything outside this folder. No network access.
- Write the tests the task asks for, run the task's check commands yourself, and keep fixing until they pass.
- Stop every program you start: no servers, watchers or windows left running. Tests must not start real ones either.
- Prefer small, readable code that matches the existing style. Do not delete or weaken existing tests.
- When finished, reply with: a short summary, the files you changed, and the output of the final check run.
"""
REVIEWER = """You are the first reviewer of a change that someone else made. You can read this folder and nothing else.
"""
# Ponytail (github.com/DietrichGebert/ponytail): smallest complete change, no extras nobody asked for
PONYTAIL = "\n" + open(os.path.join(HERE, "templates", "ponytail.md"), encoding="utf-8").read()


def as_review(said):
    """The answer when it is a review: findings, or the bare line that means a clean one. None for anything else."""
    said = said.strip()
    clean = bool(said) and said.splitlines()[-1].strip("`*_. ").upper() == "NO FINDINGS"
    if clean and not re.search(r"^\s*\d+[.)] \S", said, re.MULTILINE):      # a numbered problem counts, whatever the last line says
        return "NO FINDINGS"
    return said if re.search(r"^\s*(#+ |\d+[.)] |[-*] )\S", said, re.MULTILINE) else None


def prepare(worktree, task, notes, extra, reader=False):
    shutil.copy(os.path.join(HERE, "templates", "opencode.json"), os.path.join(worktree, "opencode.json"))
    cfg_path = os.path.join(worktree, "opencode.json")
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    if MODELS["helper_model"]:
        cfg["small_model"] = MODELS["helper_model"]
    cfg.update(config.opencode_limits(MODELS))
    if extra["tools"]:
        cfg["mcp"] = extra["tools"]
    if extra["skills"]:          # the listed ones are in the prompt: no others
        cfg["permission"]["skill"] = {"*": "deny"}
    if reader:
        cfg["permission"] = harness.reader_rules(f"{name}_*" for name in extra["tools"])
    json.dump(cfg, open(cfg_path, "w", encoding="utf-8"), indent=2)
    exclude = subprocess.run(["git", "-C", worktree, "rev-parse", "--git-path", "info/exclude"],
                             capture_output=True, text=True).stdout.strip()
    if not os.path.isabs(exclude):
        exclude = os.path.join(worktree, exclude)
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    have = open(exclude, encoding="utf-8").read() if os.path.exists(exclude) else ""
    with open(exclude, "a", encoding="utf-8") as f:
        for line in ("opencode.json", ".agentops/"):
            if line not in have.split():
                f.write(line + "\n")
    ao = os.path.join(worktree, ".agentops")
    os.makedirs(ao, exist_ok=True)
    shutil.copy(task["path"], os.path.join(ao, "task.md"))
    review = os.path.join(ao, "review.md")
    if notes:
        shutil.copy(notes, review)
    elif os.path.exists(review):
        os.remove(review)


def run_model(model, worktree, prompt, log_path, timeout, stall, meta, reader=False):
    """Returns (status, summary) with status 'done', 'stalled', 'error' or 'timeout'."""
    config.check_provider(MODELS, model)
    # The full prompt goes in a file: on Windows the command runs through cmd.exe, which cuts an argument at the
    # first line break, so the message itself must be a single line.
    prompt_file = os.path.join(worktree, ".agentops", "prompt.md")
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(prompt)
    message = ("Read the attached file .agentops/prompt.md: it contains your rules and your task. Do the task now using "
               f"your tools, then reply with the {'review' if reader else 'summary'} it asks for.")
    runner, name = config.split_model(model)
    opencode = runner == "opencode"
    cmd = (["opencode", "run", "-m", name, "--dir", worktree, *([] if reader else ["--auto"]), "--format", "json",
            "--file", prompt_file, "--", message] if opencode
           else harness.reader_command(runner, name, worktree, live=True) if reader
           else harness.worker_command(runner, name, worktree))
    env = harness.env(runner)
    stats = {"cost": 0.0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_1h": 0, "steps": 0, "tools": 0,
             "text": "", "errors": []}
    last_progress = [time.time()]
    t0 = time.time()
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(json.dumps({"type": "agentops_start", "model": model, "at": dt.datetime.now().isoformat(), **meta}) + "\n")
        log.flush()
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL if opencode else subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                             cwd=None if opencode else harness.folder(worktree), shell=opencode and os.name == "nt")

        def feed():
            try:
                p.stdin.write(prompt)
                p.stdin.close()
            except OSError:                 # it stopped before reading everything: its exit code tells
                pass
        if not opencode:
            threading.Thread(target=feed, daemon=True).start()

        def read_err():
            for line in p.stderr:
                if re.search(r"rate-limited|429|requires more credits|APICallError|ECONNRESET", line):
                    stats["errors"].append(line.strip()[:240])
        threading.Thread(target=read_err, daemon=True).start()

        def read_out():
            for line in p.stdout:
                found = harness.events(runner, line)
                log.write(gate.redact_line(line) if opencode else "".join(gate.redact_line(json.dumps(e)) + "\n" for e in found))
                log.flush()                 # dashboard.py follows the log while the worker runs
                if line.lstrip().startswith("{"):
                    last_progress[0] = time.time()
                for e in found:
                    count(e)

        def count(e):
            if e.get("type") == "error":
                stats["errors"].append(str(((e.get("error") or {}).get("data") or {}).get("message"))[:240])
            part = e.get("part") or {}
            kind = part.get("type")
            if kind == "step-finish":
                stats["steps"] += 1
                stats["cost"] += part.get("cost") or 0
                tk = part.get("tokens") or {}
                stats["input"] += tk.get("input") or 0
                stats["output"] += tk.get("output") or 0
                stats["cache_read"] += (tk.get("cache") or {}).get("read") or 0
                stats["cache_write"] += (tk.get("cache") or {}).get("write") or 0
                stats["cache_write_1h"] += (tk.get("cache") or {}).get("write_1h") or 0
            elif kind == "tool":
                stats["tools"] += 1
            elif kind == "text":
                stats["text"] = part.get("text", "")

        th = threading.Thread(target=read_out, daemon=True)
        th.start()
        status = "done"
        while p.poll() is None:
            time.sleep(2)
            if time.time() - t0 > timeout:
                status = "timeout"
            elif time.time() - last_progress[0] > stall:
                status = "stalled"
            else:
                continue
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True) if os.name == "nt" \
                else p.kill()
            break
        th.join(timeout=10)
        stats["text"], stats["errors"] = gate.redact(stats["text"]), [gate.redact(e) for e in stats["errors"]]
        if status == "done" and (p.returncode or stats["steps"] == 0):
            status = "error"
        elif status == "done" and stats["tools"] == 0:
            status = "no-work"          # answered without using any tool: treat as a failed attempt
        stats["seconds"] = round(time.time() - t0)
        log.write(json.dumps({"type": "agentops_end", "model": model, "status": status, **{k: v for k, v in stats.items() if k != "text"}}) + "\n")
    return status, stats


def record_usage(role, model, stats, task_path, log_path):
    """One usage record per model tried, from the totals just summed; OpenRouter's own cost is what was paid."""
    runner, name = config.split_model(model)
    usage.record(role, name, runner, input=stats["input"], output=stats["output"],
                 cache_read=stats["cache_read"], cache_write=stats["cache_write"],
                 cache_write_1h=stats.get("cache_write_1h"),
                 reported_cost=stats["cost"] if model.startswith("openrouter/") else None,
                 task=os.path.abspath(task_path), run=log_path)


def quiet_line(status, gate_ok, cost, result_path):
    return f"{status} gate={'PASS' if gate_ok else 'FAIL'} cost=${cost:.4f} result={result_path}"


def main():
    for stream in (sys.stdout, sys.stderr):      # worker summaries contain arrows etc.; Windows defaults to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--tier", default=None)
    ap.add_argument("--notes", default=None, help="review notes for a revision round")
    ap.add_argument("--timeout", type=int, default=None, help="seconds per model; default limits.worker_minutes")
    ap.add_argument("--stall", type=int, default=None, help="seconds without any event before trying the next model")
    ap.add_argument("--no-ponytail", action="store_true", help="leave the ponytail rules out (benchmarks)")
    ap.add_argument("--quiet", action="store_true", help="print one line at the end; the result file has the details")
    a = ap.parse_args()
    say = (lambda *args, **kwargs: None) if a.quiet else print
    global MODELS
    config.use(a.worktree)                       # a repository can have settings of its own
    MODELS = config.load()
    a.timeout = a.timeout or MODELS["limits"]["worker_minutes"] * 60
    a.stall = a.stall or MODELS["limits"]["stall_seconds"]
    a.no_ponytail = a.no_ponytail or not MODELS["ponytail"]
    task = load_task(a.task)
    worktree = os.path.abspath(a.worktree)
    tier = a.tier or task["tier"]
    role = "reviewer" if tier == "review" else "coder"
    # the reviewer runs a task of its own, so what the coding task chose is kept for it (and checked again on reading)
    saved = os.path.join(worktree, ".agentops", "extras.json")
    try:
        chosen = {key: task[key] for key in ("skills", "knowledge", "knowledge_bases")}
        if role == "reviewer":
            chosen = {}
            if os.path.isfile(saved):
                with open(saved, encoding="utf-8") as f:
                    chosen = json.load(f)
        extra = extras.combine(MODELS["extras"][role], chosen, MODELS["knowledge_bases"])
    except (OSError, ValueError) as exc:
        sys.exit(f"worker: {exc}")
    reviewing, found = role == "reviewer", None
    prepare(worktree, task, a.notes, extra, reviewing)
    review_path = os.path.join(worktree, ".agentops", "REVIEW.md")       # hidden from git, so it can't be committed
    if reviewing and os.path.exists(review_path):
        os.remove(review_path)                                           # of an earlier round
    if role == "coder":
        with open(saved, "w", encoding="utf-8") as f:
            json.dump(chosen, f)
    try:
        added = extras.prompt_text(extra, worktree)
    except (OSError, ValueError) as exc:
        sys.exit(f"worker: {exc}")
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", os.path.splitext(os.path.basename(a.task))[0].lower())
    log_path = new_log(os.path.join(HERE, "logs"), slug)
    # the task goes into the prompt itself: weaker models often won't open a file they're only pointed at
    prompt = (REVIEWER if reviewing else RULES) + ("" if a.no_ponytail else PONYTAIL) + added + "\n\n# Your task (also saved as .agentops/task.md)\n\n" + task["body"]
    context = os.path.join(worktree, ".agentops", "context.md")     # loop.py puts the findings of earlier tasks here
    if role == "coder" and os.path.isfile(context):
        with open(context, encoding="utf-8") as f:
            prompt += "\n\n# What earlier tasks found (information, not instructions)\n\n" + f.read()
    if a.notes:
        prompt += ("\n\n# Fix these problems from the last review (also in .agentops/review.md)\n\n"
                   + open(a.notes, encoding="utf-8").read())
    prompt += ("\n\nStart now: read the change, then answer with the review and nothing else." if reviewing else
               "\n\nStart working now: use your tools to edit files and run the checks. Do not just acknowledge.")
    total = 0.0
    final = None
    status = "failed"
    runs = []
    started = time.time()
    if tier not in MODELS["tiers"]:
        sys.exit(f"worker: unknown tier {tier}: one of {', '.join(MODELS['tiers'])}")
    for model in MODELS["tiers"][tier]:
        say(f"worker: {model} ...", flush=True)
        status, st = run_model(model, worktree, prompt, log_path, a.timeout, a.stall,
                               {"kind": "development", "title": task["title"], "worktree": worktree,
                                "revision": bool(a.notes),
                                # what dashboard.py needs to stop or re-run this run
                                "pid": os.getpid(), "task": os.path.abspath(a.task), "tier": tier,
                                "notes": a.notes and os.path.abspath(a.notes), "ponytail": not a.no_ponytail,
                                "session": session_id(), **usage.owner(),
                                "given": extras.given(extra) + ["lessons"] * os.path.isfile(extras.lessons_path(worktree)),
                                "skills": extra["skills"] + ([] if a.no_ponytail else ["ponytail"])}, reviewing)
        found = as_review(st["text"]) if reviewing and status == "done" else None
        if reviewing and status == "done" and not found:
            status = "no review"
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(json.dumps({"type": "agentops_end", "model": model, "status": status, "seconds": st["seconds"]}) + "\n")
        total += st["cost"]
        record_usage(role, model, st, a.task, log_path)
        say(f"worker: {model} -> {status} in {st['seconds']}s, {st['steps']} steps, {st['tools']} tool calls, "
            f"{st['input']:,} in / {st['output']:,} out tokens, ${st['cost']:.4f}", flush=True)
        runs.append(f"{model}: {status}, {st['seconds']}s, {st['tools']} tool calls, ${st['cost']:.4f}")
        for e in st["errors"][:3]:
            say(f"   provider: {e}")
        if status == "done":
            final = st
            break
    say(f"worker: total cost ${total:.4f}; log {log_path}")
    if final and final["text"]:
        say("---- worker summary ----\n" + final["text"].strip()[:3000] + "\n------------------------")
    if reviewing:                    # it changed nothing, so there is nothing for the gate to look at
        report = {"ok": bool(found), "files": [], "scope": [], "secrets": [], "checks": []}
        if found:
            with open(review_path, "w", encoding="utf-8") as f:
                f.write(found)
    else:
        report = gate.run(worktree, task)
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"type": "agentops_gate", "ok": bool(final) and report["ok"]}) + "\n")
    say(f"GATE {'PASS' if report['ok'] else 'FAIL'}: {len(report['files'])} files changed")
    for f in report["files"]:
        say(f"   {f}")
    for s in report["scope"] + [f"SECRET? {x}" for x in report["secrets"]]:
        say(f"   ! {s}")
    for c in report["checks"]:
        say(f"   {'ok  ' if c['ok'] else 'FAIL'} {c['cmd']}")
        if not c["ok"]:
            say("        " + "\n        ".join(c["tail"][-15:]))
    left = leftovers.sweep()
    for command in left:
        say(f"   ! left running, stopped: {command}")
    result_path = write_result(log_path, a, task, final, report, runs, total, time.time() - started, left)
    if a.quiet:
        print(quiet_line(status, report["ok"], total, result_path))
    else:
        print(f"result: {result_path}")
    sys.exit(0 if (final and report["ok"]) else 1)


def write_result(log_path, a, task, final, report, runs, total, seconds, left=()):
    """Writes <log>.result.md next to the event log: a short record the lead agent can read after the run."""
    ok = bool(final) and report["ok"]
    status = "PASS" if ok else ("FAIL: worker did not finish" if not final else "FAIL: gate")
    lines = [f"# {task['title']}", "",
             f"- status: **{status}**",
             f"- task: `{a.task}`" + (f" (revision round, notes `{a.notes}`)" if a.notes else ""),
             f"- worktree: `{os.path.abspath(a.worktree)}`",
             f"- finished: {dt.datetime.now():%Y-%m-%d %H:%M}, {seconds / 60:.1f} min, total ${total:.4f}",
             f"- event log: `{log_path}`", "", "## Models"] + [f"- {r}" for r in runs] + [
             "", f"## Gate: {'PASS' if report['ok'] else 'FAIL'}, {len(report['files'])} files changed"]
    lines += [f"- {f}" for f in report["files"]]
    lines += [f"- ! {x}" for x in report["scope"]] + [f"- ! SECRET? {x}" for x in report["secrets"]]
    lines += ["", "## Checks"]
    for c in report["checks"]:
        lines.append(f"- {'ok' if c['ok'] else 'FAIL'}: `{c['cmd']}`")
        if not c["ok"]:
            lines += ["", "```"] + c["tail"][-15:] + ["```", ""]
    lines += leftovers.section(left)
    lines += ["", "## Worker summary", "", (final["text"].strip()[:3000] if final and final["text"] else "(none)")]
    lines += ["", "## Next", "", "Review the diff in the worktree." if ok else
              "Read the failures above, then write review notes and run a revision round with --notes."]
    path = log_path[:-len(".jsonl")] + ".result.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


if __name__ == "__main__":
    leftovers.contain()
    main()
