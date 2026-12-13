"""Makes OpenCode usable as the orchestrator: python setup_opencode.py [--default | --remove]
Installs one plugin and one agent under ~/.config/opencode. Pick the "agentops" agent and any model in OpenCode, or
pass --default to have OpenCode start with it."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.expanduser("~"), ".config", "opencode")
FILES = {"agentops.js": os.path.join("plugins", "agentops.js"), "orchestrator.md": os.path.join("agents", "agentops.md")}


def set_default(on):
    """Sets or clears default_agent in OpenCode's global settings. A file with comments is left for the user."""
    paths = [os.path.join(CONFIG, n) for n in ("opencode.json", "opencode.jsonc")]
    path = next((p for p in paths if os.path.isfile(p)), paths[0])
    settings = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        try:
            settings = json.loads(text) if text.strip() else {}
        except ValueError:
            if on or '"default_agent"' in text:
                print(f'TODO: {"add" if on else "remove"} "default_agent": "agentops" in {path} by hand (it has comments)')
            return
    if on:
        settings["default_agent"] = "agentops"
    elif settings.get("default_agent") == "agentops":
        del settings["default_agent"]
    else:
        return
    os.makedirs(CONFIG, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    print(f"{'OpenCode now starts with the agentops agent' if on else 'removed the default agent'}: {path}")


def main(remove=False, default=False):
    if remove or default:
        set_default(not remove)
    for source, target in FILES.items():
        path = os.path.join(CONFIG, target)
        if remove:
            if os.path.exists(path):
                os.remove(path)
                print(f"removed {path}")
            continue
        with open(os.path.join(HERE, "opencode", source), encoding="utf-8") as f:
            text = f.read().replace("{HERE}", HERE.replace(os.sep, "/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"wrote {path}")


if __name__ == "__main__":
    main("--remove" in sys.argv[1:], "--default" in sys.argv[1:])
