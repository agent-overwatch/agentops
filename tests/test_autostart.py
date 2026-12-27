import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "autostart.ps1")
WINDOWS = sys.platform == "win32"


def powershell(command):
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


def run(folder, *args):
    command = f"& '{SCRIPT}' -Folder '{folder}' " + " ".join(args)
    return powershell(command)


def shortcut(path):
    """target, arguments, working folder and window style, read back through WScript.Shell."""
    command = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); "
               "$s.TargetPath; $s.Arguments; $s.WorkingDirectory; $s.WindowStyle")
    target, arguments, working, style = powershell(command).splitlines()
    return target, arguments, working, int(style)


@pytest.mark.skipif(not WINDOWS, reason="Windows shortcut files")
def test_creates_dashboard_and_watcher(tmp_path):
    out = run(tmp_path, "-NoStart")
    dashboard = tmp_path / "agentops dashboard.lnk"
    watcher = tmp_path / "agentops watcher.lnk"
    assert dashboard.exists() and watcher.exists()
    assert f"created: {dashboard}" in out
    assert f"created: {watcher}" in out
    target, arguments, working, style = shortcut(watcher)
    assert target.lower().endswith("python.exe")
    assert arguments == f'"{os.path.join(REPO, "loop.py")}" --watch'
    assert os.path.normcase(working) == os.path.normcase(REPO)
    assert style == 7


@pytest.mark.skipif(not WINDOWS, reason="Windows shortcut files")
def test_remove_deletes_both_and_can_run_again(tmp_path):
    run(tmp_path, "-NoStart")
    dashboard = tmp_path / "agentops dashboard.lnk"
    watcher = tmp_path / "agentops watcher.lnk"
    out = run(tmp_path, "-Remove")
    assert not dashboard.exists() and not watcher.exists()
    assert f"removed: {dashboard}" in out
    assert f"removed: {watcher}" in out
    assert run(tmp_path, "-Remove").strip() == ""
