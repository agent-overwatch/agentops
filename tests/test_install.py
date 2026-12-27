import json
import os
import subprocess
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


@pytest.mark.parametrize("platform, expected", [
    ("win32", "winget install -e --id Git.Git"),
    ("darwin", "brew install git"),
    ("linux", "sudo apt install git"),
])
def test_git_install_command_follows_the_platform(machine, monkeypatch, platform, expected):
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    monkeypatch.setattr(install.sys, "platform", platform)
    found = "\n".join(install.problems(copilot=False))
    assert "git is missing" in found and expected in found


def git_repo(folder, origin=None):
    subprocess.run(["git", "init", str(folder)], check=True, capture_output=True)
    if origin:
        subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", origin], check=True, capture_output=True)
    return json.dumps(str(folder))


def notes_for(machine, settings, path):
    os.makedirs(os.path.dirname(config.PATH), exist_ok=True)
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write(settings.format(path=path))
    return "\n".join(install.notes(config.load()))


def test_auto_without_origin_is_noted(machine, tmp_path):
    found = notes_for(machine, "pull_requests: auto\nrepos: {{demo: {path}}}\n", git_repo(tmp_path / "demo"))
    assert "repos.demo" in found and "origin" in found and "pull_requests: ask" in found


def test_auto_with_a_github_origin_is_not_noted(machine, tmp_path):
    repo = git_repo(tmp_path / "demo", "https://github.com/owner/demo.git")
    assert "repos.demo" not in notes_for(machine, "pull_requests: auto\nrepos: {{demo: {path}}}\n", repo)


def test_ask_without_origin_is_not_noted(machine, tmp_path):
    found = notes_for(machine, "pull_requests: ask\nrepos: {{demo: {path}}}\n", git_repo(tmp_path / "demo"))
    assert "repos.demo" not in found


def test_a_projects_own_ask_is_kept_over_the_general_auto(machine, tmp_path):
    repo = git_repo(tmp_path / "demo")
    settings = "pull_requests: auto\nrepos:\n  demo:\n    path: {path}\n    settings:\n      pull_requests: ask\n"
    assert "repos.demo" not in notes_for(machine, settings, repo)
