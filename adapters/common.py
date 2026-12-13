"""What every harness adapter shares: log lines, issue links and repository names."""
import re
import subprocess

LOG_LINES = 200
ISSUE_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)")
ISSUE_WORDS = re.compile(r"(?:\bissue #?|\(#|\b(?:closes|fixes) #)(\d+)", re.I)
ISSUE_COMMAND = re.compile(r"(?m)(?:^|&&|;)[ \t]*gh issue (?:view|comment|edit|close|reopen|develop) #?(\d+)([^\n;&|]*)")
CODING_COMMAND = re.compile(r"\b(pytest|npm (run )?test|git commit)\b")
REPOS = {}   # folder -> "owner/name" of its origin on GitHub, or None


def repo_of(cwd):
    if cwd not in REPOS:
        try:
            url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True,
                                 check=False, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError, TypeError):
            url = ""
        found = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?\s*$", url)
        REPOS[cwd] = found and found[1]
    return REPOS[cwd]


def find_issue(text):
    """(repo or None, number) of the last issue the text names, else None."""
    for pattern in (ISSUE_URL, ISSUE_WORDS):
        found = pattern.findall(text)
        if found:
            return tuple(found[-1]) if pattern is ISSUE_URL else (None, found[-1])


def issue_link(t):
    repo, number = t["issue"] or (None, None)
    repo = number and (repo or repo_of(t["cwd"]))
    return {"url": f"https://github.com/{repo}/issues/{number}", "label": f"{repo.split('/')[-1]}#{number}"} if repo else None


def describe(tool, inp):
    value = next((inp[k] for k in ("command", "filePath", "file_path", "pattern", "path", "description") if inp.get(k)), "")
    value = str(value).replace("\\", "/")
    if "filePath" in inp or "file_path" in inp or "path" in inp:
        value = "/".join(value.split("/")[-2:])
    return f"{tool} {value}"[:140]


def folder(path):
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def readable(notes):
    """The reviewer's "In plain words" bullets if it wrote them, else the notes without the markdown signs."""
    text = re.sub(r"(?m)^#+ *|\*\*|`", "", re.sub(r"(?m)^( *)[-*] ", "\\1\u2022 ", notes))
    section = re.search(r"(?ims)^#+ *in plain words *$(.*?)(?=^#|\Z)", notes)
    bullets = re.findall(r"(?m)^ *(?:[-*]|\d+\.) +(.+)", section[1]) if section else []
    if not bullets:
        return text.strip()
    head = f"{len(bullets)} problem{'s' * (len(bullets) > 1)} to fix:"
    return "\n".join([head, *("\u2022 " + b.replace("**", "").replace("`", "").strip() for b in bullets)])
