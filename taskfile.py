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
    ---
    (the instructions for the worker, in markdown)

`allowed` / `forbidden`: comma-separated globs relative to the worktree. `checks`: commands separated by " | ". `finish` (optional): commands
run before the checks and the commit, for things like a version bump.
"""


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
        "allowed": split(head.get("allowed", "")),
        "forbidden": split(head.get("forbidden", "")),
        "checks": split(head.get("checks", ""), " | "),
        "finish": split(head.get("finish", ""), " | "),
        "work_item": head.get("work_item", "").lstrip("#"),
        "tier": head.get("tier", "free"),
        "skills": split(head.get("skills", "")),
        "knowledge": split(head.get("knowledge", "")),
        "knowledge_bases": split(head.get("knowledge_bases", "")),
        "body": body.strip(),
        "path": path,
    }
