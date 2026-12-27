"""Automatic checks on a worker's changes, run before a model reviews anything.

    python gate.py --worktree PATH --task TASK.md [--json]

Checks:
  1. scope:   every changed or new file matches the task's `allowed` globs (and none of `forbidden`)
  2. secrets: no added line looks like a credential
  3. checks:  every command in the task's `checks` list exits 0 (run inside the worktree, once 1 and 2 are fine)
Exit code 0 = all passed. The report lists the changed files, each check's result and the tail of failing output.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys

from taskfile import load_task

ALWAYS_FORBIDDEN = [".github/*", "fly.toml", "deploy/*", "*.env", ".env*", "data/*"]   # projects add more per task
ALWAYS_FORBIDDEN_UNLIFTABLE = [".claude/*", "*/.claude/*", "CLAUDE.md", "*/CLAUDE.md"]   # `allowed` cannot lift these
IGNORED = {"opencode.json"}
IGNORED_PREFIXES = (".agentops/",)
IGNORED_PARTS = ("__pycache__/", ".pytest_cache/", ".ruff_cache/")
IGNORED_SUFFIXES = (".pyc",)
SECRET_PATTERNS = [
    re.compile(p) for p in (
        r"sk-[A-Za-z0-9_-]{20,}",               # OpenAI / OpenRouter style keys
        r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][^'\"]{12,}['\"]",
        r"ghp_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{30,}",
        r"AKIA[0-9A-Z]{16}",                    # AWS access key id
        r"cfut_[A-Za-z0-9]{20,}|cfat_[A-Za-z0-9]{20,}",   # Cloudflare tokens
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    )
]
SECRET_ENV = re.compile(
    r"(GH_|GITHUB_|FLY_|AWS_|AZURE_|LITESTREAM_|ADMIN_TOKEN|SENTRY_|OPENROUTER_|ANTHROPIC_|"
    r"CF_|CLOUDFLARE_|OPENAI_|CODEX_API_KEY|CLAUDE_CODE_\w*TOKEN)", re.IGNORECASE)


def safe_env():
    """os.environ without credential-shaped names, for running untrusted task checks."""
    return {k: v for k, v in os.environ.items() if not SECRET_ENV.match(k)}


def git(worktree, *args):
    return subprocess.run(["git", "-C", worktree, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def changed_files(worktree):
    files = []
    for line in git(worktree, "status", "--porcelain", "-uall").splitlines():
        for path in line[3:].split(" -> ") if line[0] in "RC" else [line[3:]]:       # a renamed file is gone under its old name
            path = path.strip().strip('"').replace("\\", "/")
            if (path in IGNORED or path.startswith(IGNORED_PREFIXES) or path.endswith(IGNORED_SUFFIXES)
                    or any(part in path for part in IGNORED_PARTS)):
                continue
            files.append(path)
    return sorted(set(files))


def matches(path, globs):
    return any(fnmatch.fnmatch(path, g) or path.startswith(g.rstrip("*")) and g.endswith("/*") for g in globs)


def overlap(one, other):
    """True when some file could match both lists of globs. It may say True for two that never meet, not the reverse."""
    def meet(a, b):
        cut = lambda g: re.split(r"[*?\[]", g, maxsplit=1)[0]
        if cut(a) == a or cut(b) == b:                        # at least one is a plain file name
            return matches(a, [b]) or matches(b, [a])
        if not (cut(a).startswith(cut(b)) or cut(b).startswith(cut(a))):
            return False
        if a.endswith("/*") or b.endswith("/*"):
            return True
        end_a, end_b = (re.split(r"[*?\]]", g)[-1] for g in (a, b))
        return end_a.endswith(end_b) or end_b.endswith(end_a)
    return any(meet(a, b) for a in one for b in other)


def added_lines(worktree, files):
    out = []
    diff = git(worktree, "diff", "--unified=0", "HEAD", "--", *files) if files else ""
    out += [l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    for f in files:   # untracked files are not in `git diff`
        if git(worktree, "ls-files", "--error-unmatch", f).strip() == "":
            try:
                with open(f"{worktree}/{f}", encoding="utf-8", errors="replace") as fh:
                    out += fh.read().splitlines()
            except (OSError, IsADirectoryError):
                pass
    return out


def look(worktree, task):
    """(changed files, what is out of bounds, what looks like a credential), without running anything."""
    files, scope, secrets = changed_files(worktree), [], []
    for f in files:
        if matches(f, ALWAYS_FORBIDDEN_UNLIFTABLE) or matches(
                f, task["forbidden"] + [g for g in ALWAYS_FORBIDDEN if not matches(f, task["allowed"])]):
            scope.append(f"forbidden: {f}")
        elif not matches(f, task["allowed"]):
            scope.append(f"outside allowed paths: {f}")
    for line in added_lines(worktree, files):
        for p in SECRET_PATTERNS:
            if p.search(line):
                secrets.append(line.strip()[:120])
    return files, scope, secrets


def run(worktree, task):
    files, scope, secrets = look(worktree, task)
    report = {"task": task["title"], "ok": bool(files), "files": files, "scope": scope if files else ["no files changed"],
              "secrets": secrets, "checks": []}
    for cmd in task["checks"] if not scope and not secrets else ():      # nothing runs on a change that is out of bounds
        try:
            r = subprocess.run(cmd, shell=True, cwd=worktree, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=900, env=safe_env())
            out = (r.stdout + r.stderr).strip().splitlines()
            report["checks"].append({"cmd": cmd, "ok": r.returncode == 0, "tail": out[-25:]})
        except subprocess.TimeoutExpired:
            report["checks"].append({"cmd": cmd, "ok": False, "tail": ["timed out after 900 s"]})
    if report["scope"] or report["secrets"] or not all(c["ok"] for c in report["checks"]):
        report["ok"] = False
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    report = run(a.worktree, load_task(a.task))
    if a.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"GATE {'PASS' if report['ok'] else 'FAIL'}: {report['task']}")
        print(f"  files ({len(report['files'])}): " + ", ".join(report["files"]))
        for s in report["scope"]:
            print(f"  scope: {s}")
        for s in report["secrets"]:
            print(f"  SECRET? {s}")
        for c in report["checks"]:
            print(f"  {'ok  ' if c['ok'] else 'FAIL'} {c['cmd']}")
            if not c["ok"]:
                print("       " + "\n       ".join(c["tail"]))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
