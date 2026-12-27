"""The settings file as the dashboard shows and changes it: only the settings named here, never the whole file.

It can hold tokens and the commands that start tool servers, so those are neither sent to the page nor taken from it. Every
change is tried on a copy first, leaves the other lines and comments as they are, and keeps a copy of the file before it."""
import copy
import datetime as dt
import fnmatch
import glob
import hashlib
import os
import re
import threading
import time

import config
import decisions
import extras
import mcp_tools
import own_servers
import yamledit

KEEP = 20                    # copies of earlier files, in ~/.agentops/backups
_SAVING = threading.Lock()
_SHOWN = [None, None]        # (file, stamp) of the last view, and that view: the page asks every 2 seconds


def _file():
    """(the file's text with plain line ends, how to turn such a text into the file's bytes, a stamp of what it holds now)"""
    try:
        with open(config.PATH, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raw = b""
    text = raw.decode("utf-8")
    mark, end = "\ufeff" * text.startswith("\ufeff"), "\r\n" if "\r\n" in text else "\n"
    return (text.removeprefix("\ufeff").replace("\r\n", "\n"), lambda t: (mark + t.replace("\n", end)).encode("utf-8"),
            hashlib.sha256(raw).hexdigest()[:16])


def _rows(cfg, shown, general, own, repo):
    """The settings of one scope that the page can change: what each is now, where that comes from and what it may become."""
    here, by = own if repo else general, {r["setting"]: r for r in shown}
    rows = []

    def add(kind, *path, items=None, **more):
        name = ".".join(path)
        row = by.get(name) or {"setting": name, "value": ", ".join(items or []), "source": config._origin(own, general, path)}
        row = dict(row, path=list(path), kind=kind, set=config._at(here, path) is not config.MISSING, **more)
        if kind == "models" and items is None:
            items = row["value"].split(", ") if row["value"] else []
        if items is not None:
            row["items"] = [i.removeprefix("opencode:") for i in items] if kind == "models" else list(items)
        rows.append(row)

    coder = config._at(config._merge(general, own), ("roles", "coder", "models"))
    harness = _harness(general, own, ("roles", "coder"))
    add("models", "roles", "coder", "models", items=[] if coder is config.MISSING else config._models("roles.coder.models", coder, harness))
    for tier in cfg["tiers"]:
        if tier != "review":
            add("models", "roles", "coder", "tiers", tier)
    for role in ("reviewer", "final", "planner", "learner", *cfg["reviewers"]):
        add("models", "roles", role, "models")
    for name in cfg["task_types"]:
        add("models", "task_types", name, "models")
    given = [(("roles", r), cfg["extras"][r]) for r in ("coder", "reviewer", "final", "planner")]
    given += [(("roles", r), v["extra"]) for r, v in cfg["reviewers"].items()]
    given += [(("task_types", n), t["extra"]) for n, t in cfg["task_types"].items()]
    for path, extra in given:
        add("names", *path, "skills", items=extra["skills"])
        add("names", *path, "knowledge_bases", items=extra["knowledge_bases"], options=list(cfg["knowledge_bases"]))
        if path[0] == "task_types":
            add("servers", *path, "tools", items=cfg["task_types"][path[1]]["mcp"], options=list(cfg["mcp_servers"]))
    add("offer", "skills", "offer", items=cfg["offer"])
    add("bases", "knowledge_bases", items=cfg["knowledge_bases"], paths=cfg["knowledge_bases"])
    add("flag", "roles", "coder", "ponytail")
    add("flag", "roles", "coder", "escalate")
    add("choice", "pull_requests", options=["ask", "auto"])
    add("choice", "questions", options=list(decisions.LEVELS))
    add("number", "unblock_attempts", low=0, high=3)
    add("model", "unblock_model")
    if not repo:                                   # these hold for the whole computer
        add("number", "limits", "openrouter_daily_usd", low=0, high=1_000_000, step="any")
        add("flag", "limits", "stop_at_budget")
        for key, (_, low, high) in config.NUMBERS.items():
            add("number", "limits", key, low=low, high=high)
        for key, looks in config.LOOKS.items():
            add("choice", "timeline", key, options=list(looks))
        add("folders", "skills", "folders", items=cfg["skill_folders"])
    return rows


def view():
    """{"file", "stamp", "scopes": [{"name": "" or a repository, "differs", "place", "rows"}]}"""
    text, _, stamp = _file()
    if _SHOWN[0] == (config.PATH, stamp, os.environ.get("AGENTOPS_DAILY_BUDGET")):
        return _SHOWN[1]
    general, shown = config.parse(text), config.settings_rows()
    scopes = [{"name": "", "differs": False, "place": [], "rows": _rows(config.load(""), shown["general"], general, {}, None)}]
    for repo in shown["repos"]:
        rows = _rows(config.load(repo["name"]), repo["all"], general, _own(general, repo["name"]), repo["name"])
        scopes.append({"name": repo["name"], "differs": any(r["set"] for r in rows), "place": repo["rows"][:2], "rows": rows})
    for scope in scopes:
        for row in scope["rows"]:
            del row["path"]
    _SHOWN[:] = (config.PATH, stamp, os.environ.get("AGENTOPS_DAILY_BUDGET")), {"file": shown["file"], "stamp": stamp, "scopes": scopes}
    return _SHOWN[1]


def rows_of(repo=None):
    """The rows of one scope, for changing them."""
    text = _file()[0]
    general, shown = config.parse(text), config.settings_rows()
    if not repo:
        return _rows(config.load(""), shown["general"], general, {}, None)
    found = next((r for r in shown["repos"] if r["name"] == repo), None)
    if not found:
        raise ValueError(f"no repository named {repo}")
    return _rows(config.load(repo), found["all"], general, _own(general, repo), repo)


def _own(general, repo):
    entry = (general.get("repos") or {}).get(repo)
    return (entry.get("settings") or {}) if isinstance(entry, dict) else {}


def _harness(general, own, path):
    """What runs a role's models when their names do not say."""
    if path[0] != "roles":
        return "opencode"
    found = config._at(config._merge(general, own), (*path[:2], "harness"))
    return config.ROLES.get(path[1], "opencode") if found is config.MISSING else found


def _stored(row, value, general, repo):
    """A value from the page as it stands in the file. What is only checked when a worker starts is checked here."""
    kind, name = row["kind"], row["setting"]
    if kind in ("models", "names", "offer", "bases", "folders", "servers") and not (
            isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)):
        raise ValueError(f"{name} must be a list of names")
    if kind == "models":
        harness = _harness(general, _own(general, repo), row["path"])
        split = [config.split_model(m.strip()) for m in value]
        return [model if own == harness else f"{own}:{model}" for own, model in split]
    if kind == "model" and not (isinstance(value, str) and config.MODEL_NAME.fullmatch(value)):
        raise ValueError(f"{name} must be a model name")
    if kind in ("names", "offer") and name.endswith((".skills", ".offer")):
        project = config.load()["repos"][repo]["path"] if repo else extras.HOME
        for skill in value:
            if skill not in row["items"]:
                extras.find_skill(skill, project)              # says so when there is none
    elif kind == "names":
        for base in value:
            if base not in row["items"] and base not in row["options"]:
                raise ValueError(f"no knowledge base named {base}: find it below first")
    if kind == "servers" and set(value) - set(row["options"]):
        raise ValueError("add the tool server below first")
    if kind in ("offer", "bases"):
        now = config._at(_own(general, repo) if repo else general, row["path"])
        now = now if isinstance(now, dict) else {}
        if kind == "bases" and set(value) - set(now):
            raise ValueError("find a knowledge base below to add it")
        return {v: now.get(v) for v in value}
    if kind == "folders":
        for folder in value:
            if not os.path.isdir(os.path.expanduser(folder)):
                raise ValueError(f"no such folder: {folder}")
    return value


def change(setting, value, repo=None, stamp=None):
    """Sets one setting, for everything or for one repository; None goes back to the general or built-in one."""
    row = next((r for r in rows_of(repo) if r["setting"] == setting), None)
    if not row:
        raise ValueError(f"{setting or 'that'} can't be changed here")
    general = config.parse(_file()[0])
    edits = [(row["path"], value if value is None else _stored(row, value, general, repo))]
    if value is None:
        scope = _own(general, repo) if repo else general
        if not row["set"]:
            raise ValueError(f"{setting} is not set here")
        role = row["path"][:2]
        if row["path"][0] == "roles" and row["path"][2:] == ["models"] and "tiers" not in config._at(scope, role) and \
                "harness" in config._at(scope, role):
            edits.append(((*role, "harness"), None))           # it only says what runs these models
    write(edits, repo, stamp)


def write(edits, repo=None, stamp=None):
    """Saves [(path, value or None to take it out)] together, or changes nothing and raises ValueError."""
    with _SAVING:
        text, encode, now = _file()
        if stamp and stamp != now:
            raise ValueError("the settings file was changed meanwhile: look at it again, then save")
        data, new = config.parse(text), text
        base = ("repos", repo, "settings") if repo else ()
        want = copy.deepcopy(data)
        entry = (data.get("repos") or {}).get(repo) if repo else None
        if isinstance(entry, str):                             # "name: path" gets room for settings
            yamledit.assign(want, base[:2], {"path": entry})
            new = yamledit.put(new, base[:2], {"path": entry})
        for path, value in edits:
            path = [*base, *path]
            if value is None and path[-2:-1] != ["offer"]:     # an offered skill with no text of its own is "name:"
                yamledit.remove(want, path)
                new = yamledit.drop(new, path)
            else:
                yamledit.assign(want, path, copy.deepcopy(value))
                new = yamledit.put(new, path, value)
        if config.parse(new) != want:
            raise ValueError("the file is written in a way this page can't change safely: edit it by hand")
        try:
            for name in ("", *config.load("", text=new)["repos"]):
                config.load(name, text=new)
        except ValueError as exc:
            raise ValueError(str(exc).replace(f"{config.PATH}: ", "").replace(config.PATH, "the file")) from None
        if new != text:
            _save(encode(new))


def _save(raw):
    path = os.path.realpath(config.PATH)
    folder = os.path.join(os.path.dirname(config.PATH), "backups")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isfile(path):
        os.makedirs(folder, exist_ok=True)
        with open(path, "rb") as f, open(os.path.join(folder, f"config-{dt.datetime.now():%Y%m%d-%H%M%S-%f}.yaml"), "xb") as kept:
            kept.write(f.read())
        for old in sorted(glob.glob(os.path.join(glob.escape(folder), "config-*.yaml")))[:-KEEP]:
            os.remove(old)
    with open(path + ".new", "wb") as f:
        f.write(raw)
    for left in range(20, -1, -1):
        try:
            return os.replace(path + ".new", path)
        except PermissionError:                                # Windows: the watcher is reading it right now
            if not left:
                os.remove(path + ".new")
                raise ValueError("the settings file is open in another program: close it and save again") from None
            time.sleep(0.05)


def _from_elsewhere(name):
    """A server's entry when it was added on the page. One written by hand can hold a key, so only its owner changes it."""
    entry = (config.parse(_file()[0]).get("mcp_servers") or {}).get(name)
    if not isinstance(entry, dict) or "from" not in entry:
        raise ValueError(f"{name or 'that'} is not a server added here: change it in the settings file")
    return entry


def use_server(name, source, stamp=None):
    """Lets AgentOps use a tool server that OpenCode or Claude Code has. Nothing it offers is allowed yet."""
    if name in config.load("")["mcp_servers"]:
        raise ValueError(f"there is already a tool server named {name}")
    found = next((s for s in own_servers.listing() if (s["name"], s["source"]) == (name, source)), None)
    if not found:
        raise ValueError("no such tool server: look again")
    if found["kind"] != "local":
        raise ValueError("a remote server can't be added here yet: its tools can't be listed")
    write([(("mcp_servers", name), {"from": source})], stamp=stamp)


def drop_server(name, stamp=None):
    _from_elsewhere(name)
    write([(("mcp_servers", name), None)], stamp=stamp)


def allow_tool(name, tool, stamp=None):
    """Allows one tool of a server by its exact name, or takes that back."""
    allow = list(_from_elsewhere(name).get("allow") or [])
    server = next((s for s in mcp_tools.view(config.load("")) if s["name"] == name), {"tools": []})
    known = next((t for t in server["tools"] if t["name"] == tool), None)
    if not known:
        raise ValueError(f"{name} has no tool named {tool}: list its tools again")
    if known["allowed"] and tool not in allow:
        wide = next(p for p in allow if fnmatch.fnmatchcase(tool, p))
        raise ValueError(f"{wide} in the settings file allows it: change that there")
    allow = [t for t in allow if t != tool] if tool in allow else [*allow, tool]
    write([(("mcp_servers", name, "allow"), allow or None)], stamp=stamp)


def check_repo(name):
    if not re.fullmatch(r"\w[\w.-]*", name):
        raise ValueError("give the repository a short name: letters, numbers, - and _")
    if name in config.load("")["repos"]:
        raise ValueError(f"there is already a repository named {name}")


def add_repo(name, path, stamp=None):
    path = os.path.expanduser(path.strip().strip('"'))
    check_repo(name)
    if not os.path.isabs(path) or not os.path.isdir(path):
        raise ValueError(f"no such folder: {path or '(empty)'}. Give its full path")
    write([(("repos", name), os.path.normpath(path).replace("\\", "/"))], stamp=stamp)


def remove_repo(name, stamp=None):
    """Takes a repository out of the settings; its folder stays as it is."""
    if name not in config.load("")["repos"]:
        raise ValueError(f"no repository named {name}")
    write([(("repos", name), None)], stamp=stamp)
