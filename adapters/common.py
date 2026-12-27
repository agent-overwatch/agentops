"""What every harness adapter shares: log lines, issue links and repository names."""
import re

import hosts
from hosts import repo_of

LOG_LINES = 200
ISSUE_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")
ISSUE_WORDS = re.compile(r"(?:\bissue #?|\(#|\b(?:closes|fixes) #|\bAB#|\bwork item #?|_workitems/edit/)(\d+)", re.I)
# (number, rest of the command): `gh issue ...` and `az boards work-item ...`
ISSUE_COMMAND = re.compile(r"(?m)(?:^|&&|;)[ \t]*(?:gh issue (?:view|comment|edit|close|reopen|develop) #?"
                           r"|az boards work-item (?:show|update)\b[^\n;&|]*?--id[ =])(\d+)([^\n;&|]*)")
CODING_COMMAND = re.compile(r"\b(pytest|npm (run )?test|git commit)\b")


def find_issue(text):
    """(repo or None, number) of the last issue or work item the text names, else None."""
    for pattern in (ISSUE_URL, ISSUE_WORDS):
        found = pattern.findall(text)
        if found:
            return tuple(found[-1]) if pattern is ISSUE_URL else (None, found[-1])


def issue_link(t):
    name, number = t["issue"] or (None, None)
    if not number:
        return None
    repo = hosts.parse(f"https://github.com/{name}") if name else repo_of(t["cwd"])
    return {"url": hosts.work_item_url(repo, number), "label": f"{repo.name.split('/')[-1]}#{number}"} if repo else None


def describe(tool, inp):
    value = next((inp[k] for k in ("command", "filePath", "file_path", "pattern", "path", "description") if inp.get(k)), "")
    value = str(value).replace("\\", "/")
    if "filePath" in inp or "file_path" in inp or "path" in inp:
        value = "/".join(value.split("/")[-2:])
    return f"{tool} {value}"[:140]


def folder(path):
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def project(cwd):
    """The repository's folder name, also for a session that works in one of its worktrees."""
    return folder(re.split(r"[\\/]\.claude[\\/]worktrees[\\/]", cwd)[0]) if cwd else ""


def readable(notes):
    """The reviewer's "In plain words" bullets if it wrote them, else the notes without the markdown signs."""
    text = re.sub(r"(?m)^#+ *|\*\*|`", "", re.sub(r"(?m)^( *)[-*] ", "\\1\u2022 ", notes))
    section = re.search(r"(?ims)^#+ *in plain words *$(.*?)(?=^#|\Z)", notes)
    bullets = re.findall(r"(?m)^ *(?:[-*]|\d+\.) +(.+)", section[1]) if section else []
    if not bullets:
        return text.strip()
    head = f"{len(bullets)} problem{'s' * (len(bullets) > 1)} to fix:"
    return "\n".join([head, *("\u2022 " + b.replace("**", "").replace("`", "").strip() for b in bullets)])
