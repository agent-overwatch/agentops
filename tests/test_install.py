import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agentops  # noqa: E402
import config  # noqa: E402
import install  # noqa: E402


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.setattr(install.shutil, "which", lambda name: name)
    monkeypatch.setattr(install, "output", lambda *command: "GitHub Copilot oauth")


def test_copilot_settings_use_nothing_but_copilot(machine):
    assert install.write_settings(copilot=True)
    assert all(m.startswith("github-copilot/") for m in install.used_models(config.load()))
    assert config.load()["final"]["harness"] == "opencode"
    assert install.problems(copilot=True) == []


def test_existing_settings_are_kept_and_reported(machine):
    install.write_settings(copilot=False)
    assert not install.write_settings(copilot=True)
    found = "\n".join(install.problems(copilot=True))
    assert "not Copilot only" in found and "not signed in to OpenRouter" in found


def test_missing_tools_and_settings_are_listed(machine, monkeypatch):
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    found = "\n".join(install.problems(copilot=False))
    assert "git is missing" in found and "OpenCode is missing" in found and "no settings file" in found


def test_a_setup_without_opencode_only_needs_what_it_uses(machine, monkeypatch):
    os.makedirs(os.path.dirname(config.PATH))
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write(agentops.minimal_config("claude", {}))
    monkeypatch.setattr(install.shutil, "which", lambda name: name if name in ("git", "claude") else None)
    assert install.problems(copilot=False) == []
    with open(config.PATH, "a", encoding="utf-8") as f:
        f.write("limits: {}\ntask_types: {support: {models: ['codex:gpt-6.2', ollama/qwen3]}}\n")
    found = "\n".join(install.problems(copilot=False))
    assert "Codex is missing" in found and "OpenCode is missing" in found and "ollama pull qwen3" in found
    assert "can read every file" in "\n".join(install.notes(config.load()))
