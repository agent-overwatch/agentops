"""One record per model call, and the list-price estimate for its tokens.

    from usage import record, price
    record("coder", "openrouter/deepseek/deepseek-v4.1-flash-1017", "opencode",
           input=1200, output=340, cache_read=800, cache_write=0, reported_cost=0.0003)

Records go to logs/usage.jsonl, one JSON line each. Prices are USD per 1M tokens, read from prices.json (Claude, by
hand) and models.json (OpenRouter `prices`, [input, output]); nothing fetches them, so a price change is a file edit.
"""
import argparse
import contextlib
import contextvars
import datetime as dt
import functools
import json
import os
import re
import sys
import time

import taskfile

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "logs", "usage.jsonl")
PRICES = os.path.join(HERE, "prices.json")
MODELS = os.path.join(HERE, "models.json")
TASK = "AGENTOPS_TASK"     # the task file (or PLAN.md) every call in this process and the ones it starts is made for
LOOP = "AGENTOPS_LOOP"     # the number of the loop.py or ask.py process that runs that task
PREFIXES = ("openrouter/", "github-copilot/", "anthropic/")
_FOR = contextvars.ContextVar("counted_for", default=(None, None))     # (task, session), see counting()
_TABLES = {}     # (price path, models path, mtimes) -> {name: {input, output, cache_read, cache_write}}


def _base(model):
    """A model name without its provider prefix or date suffix, lower case."""
    name = str(model or "").strip().lower()
    changed = True
    while changed:
        changed = False
        for prefix in PREFIXES:
            if name.startswith(prefix):
                name, changed = name[len(prefix):], True
    return re.sub(r"-\d{8}$", "", name)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _tables():
    """The price table and aliases, or empty ones when a hand-edited file is missing or broken."""
    key = (PRICES, MODELS, _mtime(PRICES), _mtime(MODELS))
    if key in _TABLES:
        return _TABLES[key]
    table, aliases = {}, {}
    try:
        with open(PRICES, encoding="utf-8") as f:
            hand = json.load(f) or {}
        table.update({_base(name): prices for name, prices in (hand.get("models") or {}).items()})
        aliases.update({alias.lower(): _base(target) for alias, target in (hand.get("aliases") or {}).items()})
    except (OSError, ValueError, TypeError, AttributeError):
        pass                 # a typo in the hand-edited file must not blank the whole dashboard
    try:
        with open(MODELS, encoding="utf-8") as f:
            openrouter = json.load(f) or {}
        for name, value in (openrouter.get("prices") or {}).items():     # [input, output] only
            table.setdefault(_base(name), {"input": value[0], "output": value[1]})
    except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError):
        pass
    _TABLES.clear()          # prices change by hand: keep one table, not one per edit
    _TABLES[key] = (table, aliases)
    return table, aliases


def price(model, tokens):
    """The list-price estimate in dollars for these tokens, or None when the model has no price."""
    table, aliases = _tables()
    name = _base(model)
    name = aliases.get(name, name)
    entry = table.get(name)
    if not isinstance(entry, dict) or "input" not in entry or "output" not in entry:
        return None
    tokens = tokens or {}
    try:
        read = entry.get("cache_read", entry["input"])
        write = entry.get("cache_write", entry["input"])
        write_1h = entry.get("cache_write_1h", write)
        return ((tokens.get("input") or 0) * entry["input"]
                + (tokens.get("output") or 0) * entry["output"]
                + (tokens.get("cache_read") or 0) * read
                + (tokens.get("cache_write") or 0) * write
                + (tokens.get("cache_write_1h") or 0) * write_1h) / 1_000_000
    except (TypeError, ValueError, KeyError):
        return None


def cache_writes(tokens):
    """Claude's cache writes, split by how long they are kept: an hour costs more than five minutes."""
    hour = (tokens.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    return {"cache_write": max((tokens.get("cache_creation_input_tokens") or 0) - hour, 0), "cache_write_1h": hour}


@contextlib.contextmanager
def counting(task, session=None):
    """Files the calls made inside it under this task: for the watcher, which works on many in one process."""
    before = _FOR.set((task, session or None))
    try:
        yield
    finally:
        _FOR.reset(before)


def record(role, model, harness, input=0, output=0, cache_read=0, cache_write=0, cache_write_1h=0,
           reported_cost=None, session=None, task=None, run=None):
    """Appends one line to logs/usage.jsonl. Never raises: a write error goes to stderr and the call goes on."""
    try:
        line = {"ts": time.time(), "role": role, "model": model, "harness": harness,
                "input": int(input or 0), "output": int(output or 0),
                "cache_read": int(cache_read or 0), "cache_write": int(cache_write or 0),
                "cache_write_1h": int(cache_write_1h or 0),
                "reported_cost": None if reported_cost is None else float(reported_cost),
                "session": session if session is not None else _FOR.get()[1] or taskfile.session_id(),
                "task": _FOR.get()[0] or os.environ.get(TASK) or task, "run": run}
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except Exception as exc:                  # noqa: BLE001 - a missing log must not stop the call
        print(f"usage: {exc}", file=sys.stderr)


def owner():
    """For a run's log: the task file it works for and the process that would start the next step, so Stop ends both."""
    task, loop = os.environ.get(TASK), os.environ.get(LOOP) or ""
    return {"owner": task, "loop": int(loop)} if task and loop.isdigit() else {}


def read(path=None):
    """The readable records in usage.jsonl; a half-written or broken line is skipped."""
    out = []
    try:
        stream = open(path or PATH, encoding="utf-8", errors="replace")
    except OSError:
        return out
    with stream:
        for line in stream:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                out.append(value)
    return out


def within(records, days, now=None):
    cutoff = (now or time.time()) - days * 86400
    return [r for r in records if float(r.get("ts") or 0) >= cutoff]


def spent_today(path=None):
    """Dollars OpenRouter charged since midnight, by its own numbers."""
    midnight = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return sum(float(r.get("reported_cost") or 0) for r in read(path) if float(r.get("ts") or 0) >= midnight)


def planner(tasks):
    """Usage records from the Claude Code / OpenCode sessions the board already read. Subagents are helpers."""
    out = []
    for task in tasks:
        last = task.get("last") or task.get("start") or 0
        for entry in task.get("usage") or []:
            tokens = entry.get("tokens") or {}
            out.append({"role": entry.get("role") or "planner", "model": entry.get("model"),
                        "harness": task.get("harness"), "session": entry.get("session"),
                        "ts": entry.get("ts") or last, "reported_cost": None,
                        "input": tokens.get("input") or 0, "output": tokens.get("output") or 0,
                        "cache_read": tokens.get("cache_read") or 0,
                        "cache_write": tokens.get("cache_write") or 0,
                        "cache_write_1h": tokens.get("cache_write_1h") or 0})
    return out


@functools.lru_cache(maxsize=4096)
def task_key(path):
    """One spelling per task file: Windows writes the same path in several ways."""
    return os.path.normcase(os.path.realpath(path)) if path else ""


def _name(path, by):
    """The name of a record's task (or its plan: the folder that holds a PLAN.md), "" for a call that has none."""
    if not path or task_key(path).startswith(task_key(os.path.join(HERE, "templates"))):
        return ""                # older records name the reviewer's own instructions instead of the task
    folder, file = os.path.split(os.path.realpath(path))
    if by == "plan":
        return os.path.basename(folder) if os.path.isfile(os.path.join(folder, "PLAN.md")) else ""
    return f"{os.path.basename(folder)}/{file.removesuffix('.md')}"


def _estimate(row):
    """The list price of a row or total. A model without a price is named as missing, not counted as nothing."""
    missing = len(row["unpriced"])
    if missing and not row["list"]:
        return "no price"
    return f"${row['list']:.4f}" + (f" + {missing} model{'s' * (missing > 1)} without a price" if missing else "")


def spent(records):
    """The total row for these records."""
    return totals(group(records))


def _is_plan(model, harness):
    name = str(harness or "").lower().replace("-", " ").replace("_", " ")
    return "claude code" in name or "copilot" in name or str(model or "").lower().startswith("github-copilot/")


def group(records, by="role"):
    """One row per role and model (or per model, session, task or plan), with token sums, money paid and the list price."""
    rows = {}
    for r in records:
        if by == "model":
            key = (str(r.get("model") or ""),)
        elif by in ("task", "plan"):
            key = (task_key(r.get("task")) if by == "task" else task_key(os.path.dirname(r.get("task") or "")),
                   ) if _name(r.get("task"), by) else ("",)
        elif by == "session":
            key = (str(r.get("session") or ""), str(r.get("role") or ""), str(r.get("model") or ""))
        else:
            key = (str(r.get("role") or ""), str(r.get("model") or ""))
        row = rows.setdefault(key, {"role": str(r.get("role") or ""), "model": str(r.get("model") or ""),
                                    "session": str(r.get("session") or ""),
                                    "name": _name(r.get("task"), by) if by in ("task", "plan") else "", "calls": 0, "input": 0, "output": 0,
                                    "cache_read": 0, "cache_write": 0, "paid": 0.0, "paid_known": False,
                                    "list": 0.0, "unpriced": [], "plan": False})
        row["calls"] += 1
        for kind in ("input", "output", "cache_read"):
            row[kind] += int(r.get(kind) or 0)
        row["cache_write"] += int(r.get("cache_write") or 0) + int(r.get("cache_write_1h") or 0)
        if r.get("reported_cost") is not None:
            row["paid_known"] = True
            row["paid"] += float(r["reported_cost"])
        if _is_plan(r.get("model"), r.get("harness")):
            row["plan"] = True
        estimate = price(r.get("model"), r)
        if estimate is not None:
            row["list"] += estimate
        elif _base(r.get("model")) not in row["unpriced"] and any(
                r.get(k) for k in ("input", "output", "cache_read", "cache_write", "cache_write_1h")):
            row["unpriced"].append(_base(r.get("model")))
    for row in rows.values():
        row["paid_label"] = (f"${row['paid']:.4f}" if row["paid_known"]
                             else "plan" if row["plan"] else "")
        row["list_label"] = _estimate(row)
        if row["plan"] and row["list_label"] != "no price":
            row["list_label"] += " (what the API would charge; not a bill)"
    return sorted(rows.values(), key=lambda r: (r["name"], r["role"], r["model"], r["session"]))


def totals(rows):
    """The total row for already grouped rows, with the same labels as a row."""
    total = {"role": "", "model": "", "session": "", "calls": 0, "input": 0, "output": 0, "cache_read": 0,
             "cache_write": 0, "paid": 0.0, "paid_known": False, "list": 0.0, "unpriced": [], "plan": False}
    for row in rows:
        for kind in ("calls", "input", "output", "cache_read", "cache_write"):
            total[kind] += row[kind]
        total["paid"] += row["paid"]
        total["paid_known"] = total["paid_known"] or row["paid_known"]
        total["plan"] = total["plan"] or row["plan"]
        total["unpriced"] = sorted({*total["unpriced"], *row["unpriced"]})
        total["list"] += row["list"]
    total["paid_label"] = (f"${total['paid']:.4f}" + (" + plan" if total["plan"] else "")
                           if total["paid_known"] else "plan" if total["plan"] else "")
    total["list_label"] = _estimate(total) if rows else ""
    return total


def summary(days=1, tasks=None, path=None):
    """Rows per role and model for the last `days`, from usage.jsonl and the planner sessions in `tasks`."""
    records = read(path) + planner(tasks or [])
    return group(within(records, days))


def _count(number):
    return f"{number:,}"


def table(rows, by="role"):
    """The same table the dashboard shows, as plain text."""
    head = (["Role", "Model"] if by == "role" else ["Model"] if by == "model"
            else [by.capitalize()] if by in ("task", "plan") else ["Session", "Role", "Model"]) + ["Calls", "Input", "Output", "Cache read", "Cache write",
                                                 "Paid", "List price"]
    body = []
    for row in rows:
        first = [row["role"], row["model"]] if by == "role" else [row["model"]] if by == "model" \
            else [row["name"] or f"(no {by})"] if by in ("task", "plan") else [row["session"], row["role"], row["model"]]
        body.append(first + [_count(row["calls"]), _count(row["input"]), _count(row["output"]),
                             _count(row["cache_read"]), _count(row["cache_write"]),
                             row["paid_label"], row["list_label"]])
    total = totals(rows)
    body.append(["Total"] + [""] * (len(head) - 8) + [_count(total["calls"]), _count(total["input"]),
                                                     _count(total["output"]), _count(total["cache_read"]),
                                                     _count(total["cache_write"]), total["paid_label"],
                                                     total["list_label"]])
    widths = [max(len(str(line[i])) for line in [head, *body]) for i in range(len(head))]
    return "\n".join("  ".join(str(value).ljust(widths[i]) for i, value in enumerate(line)).rstrip()
                     for line in [head, *body])


def _planner_tasks(days):
    """Planner sessions only for the terminal command; the dashboard passes its own, already read ones."""
    from adapters import claude_code, opencode
    now = time.time()
    tasks = list(claude_code.sessions(days * 24, now).values())
    try:
        tasks += list(opencode.sessions(days * 24, now).values())
    except (OSError, ValueError):
        pass
    return tasks


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Tokens and list prices per role and model")
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--by", choices=("role", "model", "session", "task", "plan"), default="role")
    a = ap.parse_args()
    records = read() + planner(_planner_tasks(a.days))
    print(table(group(within(records, a.days), a.by), a.by))


if __name__ == "__main__":
    main()
