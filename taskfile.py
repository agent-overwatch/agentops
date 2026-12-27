"""Task spec files: markdown with a small header.

    ---
    title: Add a slugify helper
    allowed: src/*, tests/*
    forbidden: src/legacy/*
    checks: python -m pytest -q | python -m ruff check .
    finish: python tools/bump_version.py
    skills: house-style
    knowledge_bases: billing
    tier: free
    status: todo
    after: task-pickup
    from: session id
    ---
    (the instructions for the worker, in markdown)

`type`: `development` (the default), a type that reads and answers (`investigation`, `support` or one from the
settings; ask.py runs it), or `join`, which merges the branches of the `after` tasks and tests the result.
`after`: tasks in the same folder that must be done first. A coding task then starts with their code, and any task gets
what the questions among them found.
`allowed` / `forbidden`: comma-separated globs relative to the worktree. `checks`: commands separated by " | ". `finish` (optional): commands
run before the checks and the commit, for things like a version bump.
`base` (optional): a branch to start from. `work_item` (optional): an Azure DevOps number to link.
`pull_request: no` keeps `pull_requests: auto` from opening one for a part of a larger plan.
`status` (`planned`, `todo`, `running`, `diagnosing`, `done`, `blocked`, `cancelled`) is what the watcher picks up; the watcher writes
`result`, `reason` and `pid`. A file that says `planned`, or has no `status`, is never picked up. `resume: <notes file>` (written by the
dashboard's answer box) makes the watcher go on in the task's existing worktree with those notes.
"""
import datetime as dt
import os
import re
import tempfile
import time


def load_task(path):
    text = open(path, encoding="utf-8").read()
    head, body = {}, text
    if text.startswith("---"):
        _, raw, body = text.split("---", 2)
        for line in raw.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                head[k.strip()] = v.strip()
    split = lambda s, sep=",": [x.strip() for x in s.split(sep) if x.strip()]
    return {
        "title": head.get("title", path),
        "type": head.get("type", "") or "development",
        "allowed": split(head.get("allowed", "")),
        "forbidden": split(head.get("forbidden", "")),
        "checks": split(head.get("checks", ""), " | "),
        "finish": split(head.get("finish", ""), " | "),
        "work_item": head.get("work_item", "").lstrip("#"),
        "tier": head.get("tier", "free"),
        "skills": split(head.get("skills", "")),
        "knowledge": split(head.get("knowledge", "")),
        "knowledge_bases": split(head.get("knowledge_bases", "")),
        "status": head.get("status", ""),
        "base": head.get("base", ""),
        "after": split(head.get("after", "")),
        "pull_request": head.get("pull_request", "").lower() != "no",
        "from": head.get("from", ""),
        "result": head.get("result", ""),
        "reason": head.get("reason", ""),
        "pid": head.get("pid", ""),
        "resume": head.get("resume", ""),
        "body": body.strip(),
        "path": path,
    }


def _one_line(value):
    return str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")[:300]


def set_status(path, status, **fields):
    """Rewrite only the header: status and the given fields; a field given as None is removed.
    `restarted`, the mark of an automatic retry, lasts only while the task is waiting or running.
    The body and every other header line stay byte for byte. The file is replaced atomically."""
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    if status not in ("todo", "running"):
        fields.setdefault("restarted", None)
    values = {k: None if v is None else _one_line(v) for k, v in {"status": status, **fields}.items()}
    lines = text.splitlines(keepends=True)
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None) \
        if lines and lines[0].strip() == "---" else None
    if end is None:                          # no header yet: put one on top and keep the text as the body
        new_text = "---\n" + "".join(f"{k}: {v}\n" for k, v in values.items() if v is not None) + "---\n" + text
    else:
        out, used = [], set()
        for line in lines[1:end]:
            stripped = line.rstrip("\r\n")
            key = stripped.split(":", 1)[0].strip() if ":" in stripped else None
            if key in values:
                used.add(key)
                if values[key] is not None:
                    ending = line[len(stripped):] or "\n"
                    out.append(f"{key}: {values[key]}{ending}")
            else:
                out.append(line)
        out += [f"{k}: {v}\n" for k, v in values.items() if k not in used and v is not None]
        new_text = lines[0] + "".join(out) + lines[end] + "".join(lines[end + 1:])
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".task-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def report_fields(text):
    """status, worktree, repo and task of a loop.py report. Its message can quote a worker's result, which has a status
    line of its own: the first status and, above the findings, the last of the others are the report's."""
    found = re.findall(r"^- (status|worktree|repo|task): `?\**(.*?)\**`?$", text.split("\n## Review findings\n")[0], re.M)
    return dict(found, **dict(found[:1]))


def new_log(folder, name):
    """A new, empty log. Two runs that start in the same second must not share one, so the later waits for the next."""
    while True:
        path = os.path.join(folder, f"{name}-{dt.datetime.now():%Y%m%d-%H%M%S}.jsonl")
        try:
            open(path, "x").close()
            return path
        except FileExistsError:
            time.sleep(.1)


def session_id():
    """The session that asked for this run, from whichever harness set it."""
    for name in ("AGENTOPS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID"):
        value = os.environ.get(name)
        if value:
            return value
    return None
