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
    """Every model a task can reach through the ordinary tiers and the final review."""
    models = [m for tier in ("free", "cheap", "strong", "review") for m in cfg["tiers"][tier]] + [cfg["helper_model"]]
    if cfg["final"]["harness"] == "opencode":
        models.append(cfg["final"]["model"])
    models += [cfg["learner"]] if cfg["learner"] else []
    models += [m for task in cfg["task_types"].values() for m in task["models"]]
    return list(dict.fromkeys(models))


def write_settings(copilot):
    """True when it wrote the file, False when one was already there."""
    if os.path.exists(config.PATH):
        return False
    os.makedirs(os.path.dirname(config.PATH), exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "config.copilot.example.yaml" if copilot else "config.example.yaml"), config.PATH)
    return True


def problems(copilot):
    """What still stops a task from running, each with what to do about it."""
    found = []
    if sys.version_info < (3, 11):
        found.append("Python 3.11 or newer is needed")
    if not shutil.which("git"):
        found.append("git is missing: winget install -e --id Git.Git")
    if not shutil.which("opencode"):
        found.append("OpenCode is missing: npm install -g opencode-ai (needs Node.js)")
    if not os.path.isfile(config.PATH):
        return found + ["no settings file yet: run python install.py (add --copilot for GitHub Copilot only)"]
    try:
        cfg = config.load()
    except ImportError:
        return found + ["PyYAML is missing: pip install -r requirements.txt"]
    except ValueError as exc:
        return found + [str(exc)]
    models = used_models(cfg)
    if copilot:
        others = [m for m in models if not m.startswith("github-copilot/")]
        if cfg["final"]["harness"] != "opencode":
            others.append(f"the final review on {cfg['final']['harness']}")
        if others:
            found.append(f"not Copilot only: {', '.join(others)}. Edit {config.PATH}")
    providers = output("opencode", "auth", "list")
    for prefix, label in (("github-copilot/", "GitHub Copilot"), ("openrouter/", "OpenRouter")):
        if any(m.startswith(prefix) for m in models) and label not in providers:
            found.append(f"not signed in to {label}: the user runs `opencode auth login`")
    if cfg["final"]["harness"] == "claude-code" and not shutil.which("claude"):
        found.append("the final review uses Claude Code, which is missing: install it, or set roles.final to opencode")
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
