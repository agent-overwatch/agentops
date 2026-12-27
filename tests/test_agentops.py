import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import agentops  # noqa: E402
import install  # noqa: E402


def test_requirements_file_lists_pyyaml():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "requirements.txt")
    assert "pyyaml" in open(path, encoding="utf-8").read().lower()


def test_doctor_reports_each_problem_with_fix(monkeypatch, capsys):
    monkeypatch.setattr(install, "problems", lambda copilot: ["git is missing: winget install -e --id Git.Git"])
    assert agentops.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert any(l.startswith("✗") and "winget install -e --id Git.Git" in l for l in out.splitlines())


def test_doctor_all_clear_returns_0(monkeypatch, capsys):
    monkeypatch.setattr(install, "problems", lambda copilot: [])
    assert agentops.main(["doctor"]) == 0
    assert capsys.readouterr().out.startswith("✓")


import pytest  # noqa: E402
import config  # noqa: E402


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PATH", str(tmp_path / ".agentops" / "config.yaml"))
    monkeypatch.setattr(install.shutil, "which", lambda name: name)
    monkeypatch.setattr(install, "output", lambda *command: "GitHub Copilot OpenRouter oauth")
    return tmp_path


@pytest.mark.parametrize("provider", ["copilot", "openrouter", "local"])
def test_each_provider_config_loads(machine, provider):
    os.makedirs(os.path.dirname(config.PATH))
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write(agentops.minimal_config(provider, {"app": "C:/code/app"}))
    assert config.load()["repos"]["app"]["path"] == os.path.abspath("C:/code/app")


def test_copilot_config_is_copilot_only(machine):
    assert agentops.init("copilot", {}) == 0
    cfg = config.load()
    assert {config.provider_of(m) for _, m, _ in config.reachable(cfg)} == {"github-copilot"}
    assert cfg["final"]["harness"] == "opencode"
    assert install.problems(copilot=True) == []


@pytest.mark.parametrize("provider, only", [("claude", "claude-code"), ("local", "ollama")])
def test_a_setup_with_one_provider_keeps_to_it(machine, provider, only):
    assert agentops.init(provider, {}) == 0
    assert {config.provider_of(m) for _, m, _ in config.reachable(config.load())} == {only}


def test_no_repos_still_loads(machine):
    assert agentops.init("openrouter", {}) == 0
    assert config.load()["repos"] == {}


def test_init_keeps_existing_config(machine, capsys):
    os.makedirs(os.path.dirname(config.PATH))
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write("pull_requests: auto\n")
    assert agentops.init("copilot", {}) == 0
    assert open(config.PATH, encoding="utf-8").read() == "pull_requests: auto\n"
    assert "kept" in capsys.readouterr().out


def test_unknown_provider_writes_nothing(machine):
    assert agentops.init("bing", {}) == 2
    assert not os.path.exists(config.PATH)


def test_find_repos_needs_tasks_folder(tmp_path):
    for name, tasks in (("with", True), ("without", False)):
        os.makedirs(tmp_path / name / ".git")
        if tasks:
            os.makedirs(tmp_path / name / "tasks")
    assert agentops.find_repos([str(tmp_path)]) == {"with": str(tmp_path / "with").replace(os.sep, "/")}


def skill_dir(home):
    return os.path.join(str(home), ".claude", "skills", "agentops")


def test_connect_claude_writes_skill_with_here_replaced(tmp_path):
    agentops.connect("claude", home=str(tmp_path))
    text = open(os.path.join(skill_dir(tmp_path), "SKILL.md"), encoding="utf-8").read()
    assert "{HERE}" not in text
    assert agentops.HERE.replace(os.sep, "/") in text
    assert "status: todo" in text and "loop.py" in text and "--watch" in text


def test_connect_claude_twice_is_the_same(tmp_path):
    agentops.connect("claude", home=str(tmp_path))
    first = {n: open(os.path.join(skill_dir(tmp_path), n), "rb").read() for n in os.listdir(skill_dir(tmp_path))}
    agentops.connect("claude", home=str(tmp_path))
    second = {n: open(os.path.join(skill_dir(tmp_path), n), "rb").read() for n in os.listdir(skill_dir(tmp_path))}
    assert first == second and sorted(first) == [".installed", "SKILL.md"]


def test_disconnect_removes_only_what_was_installed(tmp_path):
    agentops.connect("claude", home=str(tmp_path))
    mine = os.path.join(skill_dir(tmp_path), "notes.txt")
    open(mine, "w").write("keep")
    assert agentops.disconnect("claude", home=str(tmp_path))
    assert os.listdir(skill_dir(tmp_path)) == ["notes.txt"]
    os.remove(mine)
    agentops.connect("claude", home=str(tmp_path))
    agentops.disconnect("claude", home=str(tmp_path))
    assert not os.path.exists(skill_dir(tmp_path))


def test_disconnect_when_never_connected_is_quiet(tmp_path):
    assert agentops.disconnect("claude", home=str(tmp_path)) == []


def test_path_with_spaces_is_quoted_in_skill(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops, "HERE", "C:/Users/a b/agentops")
    agentops.connect("claude", home=str(tmp_path))
    text = open(os.path.join(skill_dir(tmp_path), "SKILL.md"), encoding="utf-8").read()
    assert 'python "C:/Users/a b/agentops/loop.py" --watch' in text


def test_connect_opencode_uses_setup_opencode(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(agentops.setup_opencode, "main", lambda remove=False, default=False: calls.append(remove))
    agentops.connect("opencode", home=str(tmp_path))
    agentops.disconnect("opencode", home=str(tmp_path))
    assert calls == [False, True]


def test_connect_all_takes_only_installed_harnesses(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops.shutil, "which", lambda name: None)
    assert agentops.connect("all", home=str(tmp_path)) == []
    monkeypatch.setattr(agentops.shutil, "which", lambda name: name if name == "claude" else None)
    assert len(agentops.connect("all", home=str(tmp_path))) == 2


def test_windows_backslash_repo_path_loads(machine):
    assert agentops.init("copilot", {"app": "C:\\code\\new\\app"}) == 0
    assert config.load()["repos"]["app"]["path"] == os.path.abspath("C:/code/new/app")


def test_init_on_kept_config_does_not_demand_copilot_only(machine, capsys):
    os.makedirs(os.path.dirname(config.PATH))
    with open(config.PATH, "w", encoding="utf-8") as f:
        f.write(agentops.minimal_config("openrouter", {}))
    assert agentops.init("copilot", {}) == 0
    assert "not Copilot only" not in capsys.readouterr().out
