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
    assert {config.provider_of(m) for _, m, _ in config.reachable(config.load())} == {"github-copilot"}
    assert config.load()["final"]["harness"] == "opencode"
    assert install.problems(copilot=True) == []


LEGACY = """roles:
  coder: {harness: opencode, models: [github-copilot/claude-haiku-5.5, github-copilot/gpt-6-luna]}
  reviewer: {harness: opencode, models: [github-copilot/gpt-6-luna]}
  final: {harness: opencode, models: [github-copilot/gpt-6.2-sol]}

pull_requests: ask
"""                                # what init --provider copilot wrote before there was a providers: setting


def settings(text):
    os.makedirs(os.path.dirname(config.PATH), exist_ok=True)
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write(text)


def test_an_older_copilot_setup_is_told_which_models_a_task_can_still_pick(machine):
    settings(LEGACY)
    found = "\n".join(install.problems(copilot=True))
    assert "not Copilot only" in found and "providers: [github-copilot]" in found
    assert "roles.coder.tiers.b-glm (openrouter/z-ai/glm-5.4)" in found and "roles.coder.tiers.local" in found
    assert install.problems(copilot=False) == []           # nothing has to be installed for a model no task asked for
    settings("providers: [github-copilot]\n" + LEGACY)
    assert install.problems(copilot=True) == []


def test_the_copilot_check_names_the_project_and_the_diagnosis(machine, tmp_path):
    (tmp_path / "shop").mkdir()
    settings(LEGACY + "unblock_model: openrouter/a/b\nrepos:\n  shop:\n    path: " + json.dumps(str(tmp_path / "shop"))
             + "\n    settings: {roles: {planner: {models: [openrouter/c/d]}}}\n")
    found = "\n".join(install.problems(copilot=True))
    assert "unblock_model (openrouter/a/b)" in found and "repos.shop: roles.planner.models (openrouter/c/d)" in found
    assert found.count("(openrouter/z-ai/glm-5.4)") == 1       # the project has it too, once is enough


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
    settings(agentops.minimal_config("claude", {}).replace("providers: [claude-code]", "# providers:"))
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
