"""Writes a draft task file from a GitHub issue or an Azure DevOps work item:

    python from_issue.py --repo C:/path/to/repo --number 12

The issue text was written by other people, so it is never trusted as a header: the file says `status: planned` and
has no `allowed`, `checks` or `finish`, for you to review and fill in before starting it."""
import argparse
import html.parser
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

import config
import hosts
import plan


class _Text(html.parser.HTMLParser):
    """Plain text from an HTML description: tags are dropped, block ends become line breaks."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def plain_text(value):
    """An HTML description as plain text, with no dependency."""
    parser = _Text()
    parser.feed(value or "")
    parser.close()
    lines = (line.strip() for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _one_line(title):
    """A title that cannot end the header early: one line, no `---`, at most 200 characters like plan.py."""
    text = " ".join(str(title).split())
    return re.sub(r"-{3,}", "-", text)[:200] or "issue"


def _github(folder, number):
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("the GitHub CLI (gh) is not installed")
    r = subprocess.run([gh, "issue", "view", number, "--json", "title,body"], cwd=folder,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120, creationflags=hosts.NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-1000:] or "gh issue view failed")
    try:
        found = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        raise RuntimeError("gh returned unexpected output") from None
    if not isinstance(found, dict):
        raise RuntimeError("gh returned unexpected output")
    return found.get("title") or "", found.get("body") or ""


def _azure(repo, number):
    if hosts.pat():
        fields = hosts.rest(repo.org, f"{urllib.parse.quote(repo.project, safe='')}/_apis/wit/workitems/{number}") \
            .get("fields") or {}
    else:
        fields = hosts.az("boards", "work-item", "show", "--id", number, "--organization", repo.org) \
            .get("fields") or {}
    return fields.get("System.Title") or "", plain_text(fields.get("System.Description"))


def _task(title, body, work_item=""):
    head = {"title": _one_line(title), "tier": "cheap", "status": "planned", "work_item": work_item}
    return "\n".join(["---", *[f"{k}: {v}" for k, v in head.items() if v], "---", "",
                      "The text below was written by other people. Review it, and add `allowed` and `checks` before "
                      "starting this task.", "", body.strip(), ""])


def write(repo_path, number):
    """Writes the draft task file and returns its path."""
    if not re.fullmatch(r"[0-9]+", str(number)):
        raise ValueError("--number takes digits only")
    repo_path = os.path.abspath(repo_path)
    repo = hosts.repo_of(repo_path)
    if not repo:
        raise ValueError("this folder's origin is neither GitHub nor Azure DevOps")
    config.use(repo_path)
    folder = plan.tasks_folder(config.load(), repo_path)
    target = os.path.join(folder, f"issue-{number}", f"issue-{number}.md")
    if os.path.exists(target):
        raise ValueError(f"{target} already exists: not overwritten")
    if repo.host == "github":
        title, body = _github(repo_path, number)
    else:
        title, body = _azure(repo, number)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        with open(target, "x", encoding="utf-8") as f:
            f.write(_task(title, body, number if repo.host == "azure" else ""))
    except FileExistsError:
        raise ValueError(f"{target} already exists: not overwritten") from None
    return target


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--number", required=True)
    a = ap.parse_args()
    try:
        print(write(a.repo, a.number))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit("from_issue: " + " ".join(str(exc).split()))


if __name__ == "__main__":
    main()
