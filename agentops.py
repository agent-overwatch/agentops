"""AgentOps in one command:

    python agentops.py init [--provider copilot|openrouter|claude|local] [--repo name=path ...]
    python agentops.py doctor [--copilot]
    python agentops.py connect claude|opencode|all
    python agentops.py disconnect claude|opencode|all

It never signs in to anything and never overwrites an existing settings file."""
import argparse
import os
import shutil
import sys

import config
import install
import setup_opencode

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = HERE                    # where the skill template lives; HERE is what the skill tells the agent to run
PROVIDERS = {          # name: (coder, reviewer, final harness, final model, label)
    "copilot": (["github-copilot/claude-haiku-5.5", "github-copilot/gpt-6-luna"], ["github-copilot/gpt-6-luna"],
                "opencode", "github-copilot/gpt-6.2-sol", "GitHub Copilot only"),
    "openrouter": (["openrouter/deepseek/deepseek-v4.1-flash-1017", "openrouter/~z-ai/glm-flash-latest"],
                   ["openrouter/deepseek/deepseek-v4.1-flash-1017"], "claude-code", "opus",
                   "OpenRouter for the workers, Claude Code for the final review"),
    "claude": (["sonnet"], ["sonnet"], "claude-code", "opus", "Claude Code for everything, no OpenCode needed"),
    "local": (["ollama/qwen3-coder:30b"], ["ollama/qwen3-coder:30b"], "opencode", "ollama/qwen3-coder:30b",
              "a local model through Ollama"),
}


def doctor_lines(copilot):
    """(ok, text) per check: one line per thing still missing, each with what to do about it. ok is None for a note."""
    try:
        extra = [(None, line) for line in install.notes(config.load())] if os.path.isfile(config.PATH) else []
    except (ImportError, ValueError):            # problems() says what is wrong with the file
        extra = []
    found = install.problems(copilot)
    if not found:
        return [(True, "everything needed is installed and configured"), *extra]
    return [(False, p) for p in found] + extra


def minimal_config(provider, repos):
    """The whole settings file for a provider: roles, a pull request rule and the repositories. Text, not YAML dumping,
    so the comments stay."""
    coder, reviewer, harness, final, _ = PROVIDERS[provider]
    worker = "claude-code" if provider == "claude" else "opencode"
    lines = ["# AgentOps settings. Everything left out keeps its built-in value; docs/configuration.md lists the rest."]
    if provider != "openrouter":                 # that one is made for two
        lines += [f"providers: [{config.provider_of(config.with_harness(final, harness))}]"
                  "    # no model of anyone else ever starts"]
    lines += ["roles:",
             f"  coder: {{harness: {worker}, models: [{', '.join(coder)}]}}",
             f"  reviewer: {{harness: {worker}, models: [{', '.join(reviewer)}]}}",
             f"  final: {{harness: {harness}, models: [{final}]}}",
             "",
             "pull_requests: ask              # \"auto\" pushes and opens one when every check has passed"]
    if repos:
        lines += ["", "repos:                          # where task files are handed to the watcher"]
        lines += [f'  {name}: "{path.replace(chr(92), "/")}"' for name, path in repos.items()]
    return "\n".join(lines) + "\n"


def find_repos(roots):
    """Git repositories directly under each root that have a tasks/ folder: name -> path."""
    found = {}
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            path = os.path.join(root, name)
            if os.path.isdir(os.path.join(path, ".git")) and os.path.isdir(os.path.join(path, "tasks")):
                found.setdefault(name, path.replace(os.sep, "/"))
    return found


def init(provider, repos):
    if provider not in PROVIDERS:
        print(f"unknown provider {provider!r}: use {', '.join(PROVIDERS)}")
        return 2
    kept = os.path.exists(config.PATH)
    if kept:
        print(f"kept your settings: {config.PATH}")
    else:
        os.makedirs(os.path.dirname(config.PATH), exist_ok=True)
        with open(config.PATH, "w", encoding="utf-8") as f:
            f.write(minimal_config(provider, repos))
        print(f"wrote settings ({PROVIDERS[provider][4]}): {config.PATH}")
    doctor(provider == "copilot" and not kept)   # a kept file is not held to the provider asked for; lists what is left to do; init itself succeeded
    return 0


def ask_provider():
    names = list(PROVIDERS)
    print("Which models should AgentOps use?")
    for i, name in enumerate(names, 1):
        print(f"  {i}) {PROVIDERS[name][4]}")
    answer = input("Number: ").strip()
    return names[int(answer) - 1] if answer.isdigit() and 0 < int(answer) <= len(names) else answer


def ask_repos(repos):
    """Offers each repository found; a --repo given on the command line is kept without asking."""
    for name, path in find_repos([os.path.dirname(HERE), os.getcwd()]).items():
        if name not in repos and input(f"Hand tasks to {name} ({path})? [y/N] ").strip().lower() == "y":
            repos[name] = path
    return repos


def _claude_dir(home):
    return os.path.join(home or os.path.expanduser("~"), ".claude", "skills", "agentops")


def _targets(target, only_installed, home=None):
    if target != "all":
        return [target]
    if not only_installed:
        return ["claude", "opencode"]
    claude = shutil.which("claude") or os.path.isdir(os.path.join(home or os.path.expanduser("~"), ".claude"))
    return [h for h, found in (("claude", claude), ("opencode", shutil.which("opencode"))) if found]


def connect(target, home=None):
    """Installs the hook-up for a harness; returns the files written (OpenCode's are reported by setup_opencode)."""
    written = []
    for harness in _targets(target, True, home):
        if harness == "opencode":
            setup_opencode.main()
            continue
        folder = _claude_dir(home)
        with open(os.path.join(SOURCE, "claude", "SKILL.md"), encoding="utf-8") as f:
            text = f.read().replace("{HERE}", HERE.replace(os.sep, "/"))
        os.makedirs(folder, exist_ok=True)
        for name, body in (("SKILL.md", text), (".installed", "SKILL.md\n.installed\n")):
            with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(body)
            written.append(os.path.join(folder, name))
    return written


def disconnect(target, home=None):
    """Removes exactly what connect installed; returns the paths removed."""
    removed = []
    for harness in _targets(target, False, home):
        if harness == "opencode":
            setup_opencode.main(remove=True)
            continue
        folder, manifest = _claude_dir(home), os.path.join(_claude_dir(home), ".installed")
        if not os.path.isfile(manifest):
            continue
        with open(manifest, encoding="utf-8") as f:
            names = [n.strip() for n in f if n.strip()]
        for name in [n for n in names if n != ".installed"] + [".installed"]:
            path = os.path.join(folder, name)
            if os.path.exists(path):
                os.remove(path)
                removed.append(path)
        if not os.listdir(folder):
            os.rmdir(folder)
    return removed


def doctor(copilot):
    lines = doctor_lines(copilot)
    for ok, text in lines:
        print(f"{ {True: '✓', False: '✗', None: '!'}[ok] } {text}")
    return 1 if any(ok is False for ok, _ in lines) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="write a short settings file")
    p.add_argument("--provider", choices=list(PROVIDERS))
    p.add_argument("--repo", action="append", default=[], metavar="NAME=PATH")
    for name in ("connect", "disconnect"):
        p = sub.add_parser(name, help=f"{name} Claude Code and/or OpenCode")
        p.add_argument("target", choices=["claude", "opencode", "all"])
    p = sub.add_parser("doctor", help="check what is installed and signed in")
    p.add_argument("--copilot", action="store_true", help="also require that nothing but GitHub Copilot is used")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        repos = dict(r.split("=", 1) for r in a.repo if "=" in r)
        if sys.stdin.isatty() and not os.path.exists(config.PATH):
            a.provider = a.provider or ask_provider()
            repos = ask_repos(repos) if not a.repo else repos
        if not a.provider:
            print("say which models to use: --provider copilot|openrouter|claude|local")
            return 2
        return init(a.provider, repos)
    if a.cmd in ("connect", "disconnect"):
        done = (connect if a.cmd == "connect" else disconnect)(a.target)
        for path in done:
            print(f"{'wrote' if a.cmd == 'connect' else 'removed'} {path}")
        if not done and a.cmd == "disconnect":
            print("nothing to remove")
        return 0
    if a.cmd == "doctor":
        return doctor(a.copilot)
    return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
