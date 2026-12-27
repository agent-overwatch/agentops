"""Sets AgentOps up on this computer, or says what is missing:

    python install.py [--copilot] [--check]

--copilot  start the settings from config.copilot.example.yaml: every role on GitHub Copilot, nothing on OpenRouter
--check    change nothing, only report

Safe to run again: an existing settings file is never overwritten. It never signs in to anything."""
import argparse
import os
import shutil
import subprocess
import sys

import config
import harness
import hosts
import setup_opencode

HERE = os.path.dirname(os.path.abspath(__file__))


def output(*command):
    exe = shutil.which(command[0])
    if not exe:
        return ""
    try:
        r = subprocess.run([exe, *command[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout + r.stderr


def used_models(cfg):
    """Every model that runs without a task asking for a special tier: what has to be installed and signed in for them."""
    return list(dict.fromkeys(m for _, m, needed in config.reachable(cfg) if needed))


def not_copilot(cfg, projects):
    """Every setting that can send a task elsewhere than GitHub Copilot, and what to do about it. [] when there is none."""
    seen, out = set(), []
    for name, one in [("", cfg), *projects.items()]:
        for setting, model, _ in config.reachable(one):
            if config.provider_of(model) != "github-copilot" and (setting, model) not in seen:
                seen.add((setting, model))
                out.append((f"repos.{name}: " if name else "") + f"{setting} ({model})")
    return [f"not Copilot only: a task can still use {', '.join(out)}. In {config.PATH}, give the roles you set Copilot "
            "models and add the line `providers: [github-copilot]`, which takes the built-in others away"] if out else []


GET = {"opencode": "OpenCode is missing: npm install -g opencode-ai (needs Node.js)",
       "claude-code": "Claude Code is missing, and the settings use it: install it, or give those roles other models",
       "codex": "Codex is missing, and the settings use it: npm install -g @openai/codex, or give those roles other models"}


def notes(cfg):
    """Things worth knowing that stop nothing."""
    out = list(cfg["warnings"])
    if any(m.startswith("codex:") for m in used_models(cfg)):
        out.append("Codex can write only in its own folder, but it can read every file your account can, also outside "
                   "the project: AgentOps cannot limit that")
    if not cfg["repos"]:
        out.append("no repos: in the settings, so the watcher has nothing to watch")
    for name, entry in cfg["repos"].items():
        if os.path.isdir(entry["path"]) and not hosts.repo_of(entry["path"]) and config.load(name)["pull_requests"] == "auto":
            out.append(f"repos.{name}: pull_requests is auto but the folder has no GitHub or Azure DevOps origin: "
                       f"add one, or set pull_requests: ask for it")
    return out


def write_settings(copilot):
    """True when it wrote the file, False when one was already there."""
    if os.path.exists(config.PATH):
        return False
    os.makedirs(os.path.dirname(config.PATH), exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "config.copilot.example.yaml" if copilot else "config.example.yaml"), config.PATH)
    return True


def git_missing():
    """How to install git here; only Windows is tested, the others are best guesses."""
    if sys.platform == "win32":
        return "git is missing: winget install -e --id Git.Git"
    if sys.platform == "darwin":
        return "git is missing: brew install git"
    return "git is missing: install it with your package manager, for example sudo apt install git"


def problems(copilot):
    """What still stops a task from running, each with what to do about it."""
    found = []
    if sys.version_info < (3, 11):
        found.append("Python 3.11 or newer is needed")
    if not shutil.which("git"):
        found.append(git_missing())
    if not os.path.isfile(config.PATH):
        return found + ([] if shutil.which("opencode") else [GET["opencode"]]) + ["no settings file yet: run python install.py (add --copilot for GitHub Copilot only)"]
    try:
        cfg = config.load()
        projects = {name: config.load(name) for name in cfg["repos"]}          # their own settings can be wrong too
    except ImportError:
        return found + ["PyYAML is missing: pip install -r requirements.txt"]
    except ValueError as exc:
        return found + [str(exc)]
    models = list(dict.fromkeys(m for c in (cfg, *projects.values()) for m in used_models(c)))
    for name in sorted({config.split_model(m)[0] for m in models}, key=config.HARNESSES.index):
        if not shutil.which(harness.PROGRAM[name]):
            found.append(GET[name])
    if copilot:
        found += not_copilot(cfg, projects)
    for name, entry in cfg["repos"].items():
        if not os.path.isdir(entry["path"]):
            found.append(f"repos.{name}: {entry['path']} is not a folder")
    local = [m.split("/", 1)[1] for m in models if m.startswith("ollama/")]
    if local:
        have = output("ollama", "list")
        found += [f"the local model {m} is not there: ollama pull {m}" for m in local if m not in have]
    providers = output("opencode", "auth", "list")
    for prefix, label in (("github-copilot/", "GitHub Copilot"), ("openrouter/", "OpenRouter")):
        if any(m.startswith(prefix) for m in models) and label not in providers:
            found.append(f"not signed in to {label}: the user runs `opencode auth login`")
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--copilot", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--default-agent", action="store_true", help="OpenCode starts with the agentops agent")
    a = ap.parse_args()
    if not a.check:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", os.path.join(HERE, "requirements.txt")],
                       check=True)
        setup_opencode.main(default=a.default_agent)
        print(f"{'wrote' if write_settings(a.copilot) else 'kept your'} settings: {config.PATH}")
    found = problems(a.copilot)
    for line in found:
        print(f"TODO: {line}")
    if not found:
        print("ready. A sign-in is only proven by a real request: see AGENTS.md, step 4.")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
