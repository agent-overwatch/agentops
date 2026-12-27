"""Adding a project on the dashboard: the computer's own folder dialog, what a folder is, and git set up in one without it.

A worker works in a git worktree, so a project needs git and at least one commit. The first commit is made here only for a
folder that has none, on the user's click. Files that look like secrets stay where they are but are left out of it."""
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
import threading

import gate

HOME = os.path.expanduser("~")
MOST_FILES, MOST_BYTES = 5000, 200_000_000        # more than this is hardly a project's own code
NOT_CODE = ("node_modules/", ".venv/", "venv/", "__pycache__/", ".DS_Store", "Thumbs.db")
SECRET_FILES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "id_rsa*", "id_ed25519*", "credentials.json",
                ".npmrc", ".pypirc", ".netrc")
EXAMPLES = (".env.example", ".env.sample", ".env.template")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PICKING = threading.Lock()


def _git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=300, creationflags=NO_WINDOW)


def _secret(folder, name):
    base = os.path.basename(name).lower()
    if base in EXAMPLES:
        return False
    if any(fnmatch.fnmatch(base, p) for p in SECRET_FILES):
        return True
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            text = f.read(1_000_000)
    except (OSError, UnicodeDecodeError):                # not text
        return False
    return any(p.search(text) for p in gate.SECRET_PATTERNS)


def _first_files(folder):
    """(files a first commit would hold, files left out of it). Git reads the folder with a place of its own to write."""
    with tempfile.TemporaryDirectory() as away:
        place = os.path.join(away, "git")
        subprocess.run(["git", "init", "-q", "--bare", place], capture_output=True, check=True, creationflags=NO_WINDOW)
        found = subprocess.run(["git", "--git-dir", place, "--work-tree", folder, "-c", "core.bare=false", "ls-files", "-o", "-z",
                                "--exclude-standard", *(f"--exclude={p}" for p in NOT_CODE)], cwd=folder, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=300)
    names = sorted(n for n in found.stdout.split("\0") if n and not n.startswith(".git/"))
    inner = next((n.rstrip("/") for n in names if n.endswith("/")), None)
    if inner:
        raise ValueError(f"this folder holds another git project: {inner}. Add that one instead")
    size = sum(os.path.getsize(os.path.join(folder, n)) for n in names[:MOST_FILES + 1] if os.path.isfile(os.path.join(folder, n)))
    if len(names) > MOST_FILES or size > MOST_BYTES:
        raise ValueError(f"this folder has more than {MOST_FILES} files or {MOST_BYTES // 1_000_000} MB: set up git in it yourself, "
                         "with a .gitignore for what is not code")
    out = [n for n in names if _secret(folder, n)]
    return [n for n in names if n not in out], out


def look(path):
    """What a folder is, changing nothing: {"path", "name", "state", "inside", "files", "left_out"}. `state` is "ready", "new"
    (no git) or "empty" (git without a commit). A folder inside a project gives that project."""
    path = os.path.expanduser(str(path or "").strip().strip('"'))
    if not os.path.isabs(path) or not os.path.isdir(path):
        raise ValueError(f"no such folder: {path or '(empty)'}. Give its full path")
    path, inside = os.path.normpath(path), False
    top = _git(path, "rev-parse", "--show-toplevel").stdout.strip()
    if top and not os.path.samefile(top, path):
        path, inside = os.path.normpath(top), True
    state = "new" if not top else "ready" if _git(path, "rev-parse", "--verify", "-q", "HEAD").returncode == 0 else "empty"
    files, left_out = [], []
    if state != "ready":
        home, here = (os.path.normcase(os.path.realpath(p)).rstrip(os.sep) + os.sep for p in (HOME, path))
        if home.startswith(here):                        # a drive, the folder with everybody's files, or your own
            raise ValueError("this folder holds too much to be one project: make a folder for it")
        files, left_out = _first_files(path)
    name = re.sub(r"[^\w.-]+", "-", os.path.basename(path)).strip("-.") or "project"
    return {"path": path, "name": name, "state": state, "inside": inside, "files": len(files), "left_out": left_out}


def setup(path):
    """Git and a first commit, for a folder without. Raises ValueError when it can't; a folder with commits is not touched."""
    found = look(path)
    path = found["path"]
    if found["state"] == "ready":
        raise ValueError("this folder already is a git project")
    if not (os.environ.get("GIT_AUTHOR_EMAIL") or _git(path, "config", "user.email").stdout.strip()):
        raise ValueError('git does not know who you are yet: run git config --global user.name "Your name" and '
                         'git config --global user.email "you@example.com" once')
    steps = [["init", "-q", "-b", "main"]] if found["state"] == "new" else []
    for step in steps:
        _must(path, *step)
    exclude = _must(path, "rev-parse", "--git-path", "info/exclude").strip()
    exclude = exclude if os.path.isabs(exclude) else os.path.join(path, exclude)
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    with open(exclude, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n# left out by AgentOps when it set this project up\n" + "".join(
            f"{p}\n" for p in (*NOT_CODE, *("/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", n) for n in found["left_out"]))))
    _must(path, "add", "-A")
    _must(path, "commit", "-q", "--allow-empty", "-m", "Start")


def _must(path, *args):
    done = _git(path, *args)
    if done.returncode:
        raise ValueError(f"git {args[0]} failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout


def pick(start=""):
    """The folder the user picks in the computer's own dialog, or "" when they cancel. It runs in a program of its own: a
    window needs the main thread, and the dashboard's threads answer pages."""
    if not _PICKING.acquire(blocking=False):
        raise ValueError("the folder dialog is already open: look behind the other windows")
    try:
        exe = re.sub(r"pythonw(\.exe)?$", r"python\1", sys.executable, flags=re.I)
        start = start if start and os.path.isdir(os.path.expanduser(start)) else ""
        done = subprocess.run([exe, os.path.abspath(__file__), "--pick", start], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=900, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ValueError("the folder dialog was open for too long: try again") from None
    finally:
        _PICKING.release()
    if done.returncode:
        raise ValueError("the folder dialog could not open: type the folder instead")
    found = done.stdout.strip()
    return os.path.normpath(found) if found else ""


def _dialog(start):
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)                    # the browser has the focus: without this it opens behind it
    return filedialog.askdirectory(parent=root, initialdir=os.path.expanduser(start) or None, mustexist=True,
                                   title="Pick a folder for AgentOps")


if __name__ == "__main__" and sys.argv[1:2] == ["--pick"]:
    sys.stdout.reconfigure(encoding="utf-8")
    print(_dialog(sys.argv[2] if len(sys.argv) > 2 else ""))
