"""Makes OpenCode usable as the orchestrator: python setup_opencode.py [--remove]
Installs one plugin and one agent under ~/.config/opencode. Pick the "agentops" agent and any model in OpenCode."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.expanduser("~"), ".config", "opencode")
FILES = {"agentops.js": os.path.join("plugins", "agentops.js"), "orchestrator.md": os.path.join("agents", "agentops.md")}


def main(remove=False):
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
    main("--remove" in sys.argv[1:])
