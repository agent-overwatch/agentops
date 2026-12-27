"""Finds skills and document folders on this computer, for the dashboard's search. It only reads, asks no model, and puts
nothing to use until use() is called for one of them."""
import difflib
import os
import re
import shutil

import config
import extras
import settings

SKIP = {"node_modules", "worktrees", "__pycache__", "venv", "dist", "build", "target", "site-packages", "vendor", "fixtures"}
DOC_FOLDERS = {"docs", "doc", "documentation", "wiki", "kb", "knowledge", "knowledge-base", "notes", "guides", "handbook"}
PAGES = (".md", ".mdx", ".txt", ".rst", ".adoc")
DEPTH = 9                     # folders below a place; plugins keep their skills about that deep
YOURS, PLUGINS = "Your skills", "Plugins"
FILLER = {"a", "an", "and", "the", "to", "of", "for", "in", "on", "with", "how", "do", "i", "my", "is", "are", "that", "when", "use",
          "skill", "skills"}
_TEXTS = {}                   # path -> (time of the file, its lower-case text)


def places(cfg):
    """[(what the page calls it, folder, does it hold documents too)], what matters most first."""
    home = lambda *parts: os.path.join(extras.HOME, *parts)
    yield from ((YOURS, home(*p), False) for p in ((".claude", "skills"), (".codex", "skills"), (".config", "opencode", "skills"),
                                                   (".agents", "skills"), extras.COPIES))
    yield from ((name, entry["path"], True) for name, entry in cfg["repos"].items())
    yield from ((os.path.basename(os.path.normpath(f)), os.path.expanduser(f), True) for f in cfg["skill_folders"])
    yield from ((PLUGINS, folder, False) for folder in (
        home(".claude", "plugins"), home(".codex", "plugins"), home(".codex", ".tmp", "plugins"),
        os.path.join(os.environ.get("LOCALAPPDATA") or home("AppData", "Local"), "Claude-Data")))


def _walk(root, docs, repo):
    """("skill", folder) and ("kb", folder) below a place. A document folder is one thing, with all that is in it."""
    root = os.path.normpath(root)
    for folder, folders, files in os.walk(root):
        inside = os.path.relpath(folder, root)
        depth = 0 if inside == "." else inside.count(os.sep) + 1
        if "SKILL.md" in files:
            folders[:] = []
            yield "skill", folder
            continue
        pages = sum(f.lower().endswith(PAGES) for f in files)
        name = os.path.basename(folder).lower()
        if docs and (depth and name in DOC_FOLDERS or not repo and pages > 1):
            if pages or any(f.lower().endswith(PAGES) for _, _, below in os.walk(folder) for f in below):
                yield "kb", folder
                folders[:] = []
                continue
        folders[:] = [] if depth >= DEPTH else [
            f for f in folders if f not in SKIP and not os.path.islink(os.path.join(folder, f))
            and (not docs or not f.startswith(".") or f in (".claude", ".opencode", ".codex", ".agents")) and f != ".git"]


def scan(cfg):
    """{"items": [{"kind", "name", "description", "source", "path", "copies"}], "missing": folders that are not there}.
    The same skill in several places is one item, from the place that matters most."""
    found, missing = {}, [f for f in cfg["skill_folders"] if not os.path.isdir(os.path.expanduser(f))]
    for rank, (source, root, docs) in enumerate(places(cfg)):
        rank = rank if source != YOURS else 0
        repo = source in cfg["repos"]
        for kind, path in _walk(root, docs, repo):
            try:
                if kind == "skill":
                    name, says = os.path.basename(path), extras.describe(os.path.join(path, "SKILL.md"))
                    when = os.path.getmtime(os.path.join(path, "SKILL.md"))
                else:
                    inside = os.path.relpath(path, root)
                    name = source if inside == "." else f"{source}-{inside}" if repo else os.path.basename(path)
                    name, says, when = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"), extras.describe_base(path), 0
            except (OSError, ValueError) as exc:
                if kind == "skill":
                    continue
                name, says, when = os.path.basename(path), str(exc), 0
            item = {"kind": kind, "name": name, "description": says, "source": source, "path": path, "copies": 1}
            key = (kind, name.lower(), says) if kind == "skill" else (kind, os.path.normcase(os.path.realpath(path)))
            if key not in found:
                found[key] = [rank, -when, item]
                continue
            old = found[key]
            item["copies"] = old[2]["copies"] = old[2]["copies"] + (kind == "skill")
            if (rank, -when) < tuple(old[:2]):
                found[key] = [rank, -when, item]
    order = sorted(found.values(), key=lambda f: (f[0], f[2]["kind"] != "skill", f[2]["name"].lower()))
    return {"items": [item for _, _, item in order], "missing": missing}


def _stem(word):
    """debugging, debugs and debug are one word; so are fix, fixes and fixing."""
    for end in ("ings", "ing", "ied", "ies", "ed", "es", "s"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)] + ("y" if end in ("ied", "ies") else "")
            break
    return word[:-1] if len(word) > 3 and (word[-1] == word[-2] or word[-1] == "e") else word


def _words(text):
    return {_stem(w) for w in re.findall(r"[^\W_]+", text.lower())}


def _body(item):
    path = os.path.join(item["path"], "SKILL.md")
    if item["kind"] != "skill":
        return set()
    try:
        when = os.path.getmtime(path)
        if _TEXTS.get(path, (None,))[0] != when:
            with open(path, encoding="utf-8", errors="replace") as f:
                _TEXTS[path] = when, _words(f.read(extras.LIMIT))
        return _TEXTS[path][1]
    except OSError:
        return set()


def _points(word, name, says, body):
    """How well one typed word fits: its name counts most, then the description, then a mention in the text."""
    starts = lambda words: len(word) > 2 and any(w.startswith(word) for w in words)
    if word in name:
        return 12
    if starts(name):
        return 9
    if word in says:
        return 6
    if starts(says):
        return 4
    if len(word) > 3 and difflib.get_close_matches(word, name, 1, 0.8):
        return 3
    return 1 if word in body else 0


def search(items, text):
    """The items that fit the typed words, best first. All of them, in their own order, when nothing is typed."""
    words = _words(" ".join(w for w in re.findall(r"[^\W_]+", text.lower()) if w not in FILLER)) or _words(text)
    if not words:
        return list(items)
    scored = []
    for place, item in enumerate(items):
        name, says, body = _words(item["name"]), _words(item["description"]), _body(item)
        points = [_points(w, name, says, body) for w in words]
        fits = sum(p > 0 for p in points)
        if fits * 2 >= len(words):
            scored.append((-fits, -sum(points), place, item))
    return [s[-1] for s in sorted(scored, key=lambda s: s[:3])]


def text(item):
    """What a worker would be given: the skill itself, or the list of a folder's documents."""
    return extras._read(os.path.join(item["path"], "SKILL.md")) if item["kind"] == "skill" else extras.base_index(item["path"])


def use(item, target, repo=None, stamp=None):
    """Gives an item to a role or task type (`target`), or offers it to the planner ("offer"); returns what was done."""
    rows = {r["setting"]: r for r in settings.rows_of(repo)}
    key = "skills" if item["kind"] == "skill" else "knowledge_bases"
    row = rows["skills.offer" if item["kind"] == "skill" else "knowledge_bases"] if target == "offer" else \
        rows.get(f"roles.{target}.{key}") or rows.get(f"task_types.{target}.{key}")
    if not row:
        raise ValueError(f"no role named {target}")
    where = "the planner" if target == "offer" else target
    if item["kind"] == "kb":
        return _use_base(item, target, row, rows["knowledge_bases"]["paths"], where, repo, stamp)
    name = item["name"]
    if name in row["items"]:
        raise ValueError(f"{where} already has {name}")
    copied = _copy(item, config.load("")["repos"][repo]["path"] if repo else extras.HOME)
    try:
        if target == "offer":
            settings.write([((*row["path"], name), None)], repo, stamp)
        else:
            settings.write([(row["path"], [*row["items"], name])], repo, stamp)
    except (OSError, ValueError):
        if copied:
            shutil.rmtree(copied, ignore_errors=True)
        raise
    return f"{where} now has {name}" + (f". It was copied to {copied}, so an update can't change it" if copied else "")


def _copy(item, project):
    """The folder a skill was copied to, or None when workers find it by name already. Only SKILL.md is what they read."""
    name, file = item["name"], os.path.join(item["path"], "SKILL.md")
    if not config.SKILL_NAME.fullmatch(name):
        raise ValueError(f"{name} can't be used: a skill's folder is named with letters, numbers, - and _")
    wanted = extras._read(file)                            # says so when it is too long
    try:
        there = extras.find_skill(name, project)
    except ValueError:
        folder = os.path.join(extras.HOME, *extras.COPIES, name)
        os.makedirs(folder, exist_ok=True)
        shutil.copyfile(file, os.path.join(folder, "SKILL.md"))
        return folder
    if extras._read(there) != wanted:
        raise ValueError(f"another skill named {name} is already in {os.path.dirname(there)}: rename one of them first")
    return None


def _use_base(item, target, row, bases, where, repo, stamp):
    extras.documents(item["path"])                         # says so when it is too big
    same = lambda path: os.path.normcase(os.path.realpath(extras.base_folder(path))) == os.path.normcase(os.path.realpath(item["path"]))
    name, edits = next((n for n, p in bases.items() if same(p)), None), []
    if name and (target == "offer" or name in row["items"]):
        raise ValueError(f"{where} already has {name}")
    if not name:
        name, number = item["name"], 2
        while name in bases:
            name, number = f"{item['name']}-{number}", number + 1
        edits.append((("knowledge_bases", name), item["path"].replace("\\", "/")))
    if target != "offer":
        edits.append((row["path"], [*row["items"], name]))
    settings.write(edits, repo, stamp)
    return f"{where} now has {name}"
