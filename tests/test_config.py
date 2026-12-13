import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402


def load(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "PATH", str(path))
    return config.load()


def test_without_a_file_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / "none.yaml"))
    cfg = config.load()
    assert cfg["final"] == {"harness": "claude-code", "model": "opus"} and cfg["tiers"]["review"]


def test_roles_replace_the_built_in_models(tmp_path, monkeypatch):
    cfg = load(tmp_path, monkeypatch, "roles:\n  coder:\n    models: [github-copilot/gpt-6.2-sol]\n"
                                      "  final:\n    harness: opencode\n    models: [github-copilot/gpt-6.2-sol]\n")
    assert cfg["tiers"]["cheap"] == cfg["tiers"]["free"] == ["github-copilot/gpt-6.2-sol"]
    assert cfg["final"]["harness"] == "opencode"


@pytest.mark.parametrize("text", ["roles:\n  coder:\n    models: ['a & calc']\n",
                                  "roles:\n  coder:\n    harness: codex\n",
                                  "roles:\n  final:\n    harness: opencode\n"])
def test_bad_settings_are_refused(tmp_path, monkeypatch, text):
    with pytest.raises(ValueError):
        load(tmp_path, monkeypatch, text)
