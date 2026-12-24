import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402
import extras  # noqa: E402
import open_pr  # noqa: E402
import usage  # noqa: E402
from adapters import opencode  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_opencode(tmp_path, monkeypatch):
    """The board must not read this machine's OpenCode sessions during tests."""
    monkeypatch.setattr(opencode, "DB", str(tmp_path / "no-opencode.db"))
    monkeypatch.setattr(opencode, "WAITING", str(tmp_path / "no-waiting.jsonl"))
    monkeypatch.setattr(opencode, "CACHE", {})


@pytest.fixture(autouse=True)
def no_real_settings(tmp_path, monkeypatch):
    """Tests never read this machine's settings (which may open pull requests) or write its ready markers
    and usage records."""
    monkeypatch.setattr(config, "PATH", str(tmp_path / "no-config.yaml"))
    monkeypatch.setattr(open_pr, "READY", str(tmp_path / "ready"))
    monkeypatch.setattr(usage, "PATH", str(tmp_path / "usage.jsonl"))
    monkeypatch.setattr(extras, "LEARNING", str(tmp_path / "learning"))
    for name in ("AZURE_DEVOPS_EXT_PAT", "AGENTOPS_DAILY_BUDGET", config.PROJECT, usage.TASK):
        monkeypatch.setenv(name, "")                 # set, so that what a test's code puts there is taken back
        monkeypatch.delenv(name)
