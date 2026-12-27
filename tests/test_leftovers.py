"""What a worker leaves running is stopped and named. These start real programs, each in a process of its own: a test
that called contain() here would put pytest itself in the job."""
import os
import subprocess
import sys
import textwrap
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import leftovers  # noqa: E402
import loop  # noqa: E402
import run_worker  # noqa: E402

windows = pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
SLEEPER = "import time; time.sleep(60)  # left-by-a-worker"


def run(tmp_path, body):
    """Runs `body` in a fresh Python that may import AgentOps; returns what it printed."""
    script = tmp_path / "run.py"
    script.write_text(f"import os, subprocess, sys, time\nsys.path.insert(0, {HERE!r})\nimport leftovers\n"
                      + textwrap.dedent(body), encoding="utf-8")
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def gone(pid):
    for _ in range(50):
        if not loop._pid_running(pid):
            return True
        time.sleep(.1)
    return False


@windows
def test_a_detached_program_is_stopped_and_named(tmp_path):
    out = run(tmp_path, f"""
        leftovers.contain()
        p = subprocess.Popen([sys.executable, "-c", {SLEEPER!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        print(p.pid)
        print(leftovers.sweep())
    """)
    pid, found = out.splitlines()
    assert "left-by-a-worker" in found
    assert gone(pid)


@windows
def test_a_program_started_through_a_shortcut_is_stopped_too(tmp_path):
    """How it happened: a test ran a script that starts a .lnk with Start-Process, and the script had already ended."""
    (tmp_path / "sleeper.py").write_text("import os, time\nopen('pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    (tmp_path / "start.ps1").write_text(
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(\"$PSScriptRoot\\a.lnk\")\n"
        f"$s.TargetPath = '{sys.executable}'\n$s.Arguments = 'sleeper.py'\n"
        "$s.WorkingDirectory = $PSScriptRoot\n$s.WindowStyle = 7\n$s.Save()\nStart-Process \"$PSScriptRoot\\a.lnk\"\n")
    out = run(tmp_path, f"""
        leftovers.contain()
        os.chdir({str(tmp_path)!r})
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "start.ps1"], check=True)
        for _ in range(100):
            if os.path.exists("pid") and open("pid").read():
                break
            time.sleep(.1)
        print(leftovers.sweep())
    """)
    assert "sleeper.py" in out
    assert gone((tmp_path / "pid").read_text())


@windows
def test_nothing_outlives_a_run_that_is_killed_before_it_can_sweep(tmp_path):
    out = run(tmp_path, f"""
        leftovers.contain()
        p = subprocess.Popen([sys.executable, "-c", {SLEEPER!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.DETACHED_PROCESS)
        print(p.pid, flush=True)
        os._exit(0)
    """)
    assert gone(out.strip())


@windows
def test_a_program_that_ends_by_itself_in_time_is_not_reported(tmp_path):
    out = run(tmp_path, """
        leftovers.contain()
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(.3)"])
        print(leftovers.sweep())
    """)
    assert out.strip() == "[]"


def test_without_contain_nothing_is_touched():
    assert leftovers.sweep() == []


def test_the_worker_result_names_what_was_left_running(tmp_path):
    args = type("Args", (), {"task": "t.md", "notes": None, "worktree": str(tmp_path)})
    report = {"ok": True, "files": [], "scope": [], "secrets": [], "checks": []}
    log = str(tmp_path / "t.jsonl")
    text = open(run_worker.write_result(log, args, {"title": "T"}, {"text": "done"}, report, [], 0, 1,
                                        ["python loop.py --watch"]), encoding="utf-8").read()
    assert "## Left running\n\n- `python loop.py --watch`" in text
    text = open(run_worker.write_result(log, args, {"title": "T"}, {"text": "done"}, report, [], 0, 1), encoding="utf-8").read()
    assert "Left running" not in text


def test_the_loop_report_names_what_its_workers_and_checks_left(tmp_path, monkeypatch):
    monkeypatch.setattr(loop, "LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(loop.leftovers, "sweep", lambda: ["node server.js"])
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    task = tmp_path / "t.md"
    task.write_text("---\ntitle: T\nallowed: a.txt\nchecks: git --version\n---\nDo it", encoding="utf-8")
    worker = lambda *a: (False, "# T\n\n## Left running\n\n- `python loop.py --watch`\n\n## Worker summary\n\nno")
    loop.run_loop(str(repo), str(task), "cheap", "opus", worker, None, None)
    text = next((tmp_path / "logs").glob("loop-t-*.md")).read_text(encoding="utf-8")
    assert "## Left running" in text
    assert "- `python loop.py --watch`" in text and "- `node server.js`" in text
