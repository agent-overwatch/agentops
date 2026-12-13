"""What a role gets besides its task: the skills and knowledge files listed for it in the settings file."""
import glob
import os

HOME = os.path.expanduser("~")
LIMIT = 40_000   # characters per file: more than this crowds the task out of a cheap model's context


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read(LIMIT + 1)
    if len(text) > LIMIT:
        raise ValueError(f"{path} is longer than {LIMIT} characters: split it or point to a summary")
    return text.strip()


def find_skill(name, worktree):
    """The SKILL.md for a name, or for a folder or file path. Your own skills win over the project's."""
    path = os.path.expanduser(name)
    if os.path.isabs(path):
        places = [path, os.path.join(path, "SKILL.md")]
    else:
        roots = [os.path.join(HOME, ".claude", "skills"), os.path.join(HOME, ".config", "opencode", "skills"),
                 *glob.glob(os.path.join(HOME, ".claude", "skills", "synced", "*")),
                 os.path.join(worktree, ".opencode", "skills"), os.path.join(worktree, ".claude", "skills")]
        places = [os.path.join(root, name, "SKILL.md") for root in roots]
    for place in places:
        if os.path.isfile(place):
            return place
    raise ValueError(f"skill not found: {name}")


def find_file(name, worktree):
    """A knowledge file. A relative path is inside the project, and a link must not lead out of it."""
    path = os.path.expanduser(name)
    if not os.path.isabs(path):
        root = os.path.realpath(worktree)
        path = os.path.realpath(os.path.join(root, path))
        if os.path.commonpath([root, path]) != root:
            raise ValueError(f"knowledge file is outside the project: {name}")
    if not os.path.isfile(path):
        raise ValueError(f"knowledge file not found: {name}")
    return path


def prompt_text(extra, worktree):
    """Text to add to the role's prompt: "" when nothing is listed."""
    parts = [f"# Skill: {name}\n\n{_read(find_skill(name, worktree))}" for name in extra["skills"]]
    parts += [f"# Reference: {name}\n\n{_read(find_file(name, worktree))}" for name in extra["knowledge"]]
    return "".join("\n\n" + part for part in parts)
