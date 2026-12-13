import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from adapters import opencode  # noqa: E402


@pytest.fixture(autouse=True)
def no_real_opencode(tmp_path, monkeypatch):
    """The board must not read this machine's OpenCode sessions during tests."""
    monkeypatch.setattr(opencode, "DB", str(tmp_path / "no-opencode.db"))
    monkeypatch.setattr(opencode, "WAITING", str(tmp_path / "no-waiting.jsonl"))
    monkeypatch.setattr(opencode, "CACHE", {})
