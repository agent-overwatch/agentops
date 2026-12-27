"""Settings: models.json, with ~/.agentops/config.yaml (config.example.yaml) laid over it. The file is read only from
the user's home folder, never from a repository. The secrets it may hold are the Azure DevOps token and MCP server
environment entries."""
import difflib
import json
import os
import re

import decisions
import own_servers

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(os.path.expanduser("~"), ".agentops", "config.yaml")
MODEL_NAME = re.compile(r"[\w.~:@-]+(/[\w.~:@-]+)*")     # a name reaches cmd.exe, so nothing else gets in
SERVER_NAME = re.compile(r"[a-z][a-z0-9-]*")              # no "_": it separates server from tool
TOOL_NAME = re.compile(r"[A-Za-z0-9_.*-]+")
SKILL_NAME = re.compile(r"\w[\w.-]*")                    # a name, never a path
TASK_TYPES = {                   # besides "development", which is loop.py. The settings file can change or add to these
    "support": ("help with a problem or question about how something works or should be done",
                "Find the answer in the documentation first, then the code. Give the steps to take, in order."),
    "investigation": ("find out why something happens, without changing anything",
                      "Report what you found, the evidence for it, the most likely cause, how sure you are and what "
                      "to check next."),
}
HARNESSES = ("opencode", "claude-code", "codex")      # what can run a model; see harness.py
ROLES = {"coder": "opencode", "reviewer": "opencode", "final": "claude-code", "planner": "opencode",
         "learner": "opencode"}                       # name: harness when the settings do not say
ORDINARY = ("free", "cheap", "strong", "review")      # the tiers a task gets without naming a special one
PROJECT = "AGENTOPS_PROJECT"                          # the repos: name whose own settings apply, set by use()
KNOWN = {
    "": ("providers", "roles", "pull_requests", "questions", "unblock_attempts", "unblock_model", "azure_devops", "knowledge_bases",
         "mcp_servers", "repos", "task_types", "limits", "skills", "timeline"),
    "timeline": ("waiting", "running"),
    "skills": ("offer", "folders"),
    "roles.*": ("harness", "models", "skills", "knowledge", "knowledge_bases", "tools", "instructions"),
    "roles.coder": ("tiers", "ponytail", "escalate"),
    "task_types.*": ("description", "instructions", "models", "tools", "skills", "knowledge", "knowledge_bases"),
    "limits": ("openrouter_daily_usd", "stop_at_budget", "tasks_per_day", "fix_rounds", "worker_minutes",
               "stall_seconds"),
    "azure_devops": ("token",),
}
PER_PROJECT = ("providers", "roles", "task_types", "pull_requests", "questions", "unblock_attempts", "unblock_model",
               "skills", "knowledge_bases")                      # what repos.<name>.settings can hold
LOOKS = {                                              # how the dashboard draws time that passes; the first is the default
    "waiting": ("soft", "line", "fade", "outline", "stripes"), "running": ("glow", "stripes")}
NUMBERS = {                                            # limits: default, lowest, highest
    "tasks_per_day": (0, 0, 1000), "fix_rounds": (2, 0, 5), "worker_minutes": (40, 1, 600), "stall_seconds": (300, 30, 3600)}


def split_model(name):
    """(harness, model) from a model name; "claude-code:opus" names its harness, anything else is OpenCode's."""
    harness, _, model = name.partition(":")
    return (harness, model) if model and harness in HARNESSES else ("opencode", name)


def with_harness(name, runner):
    """A model name typed without its harness belongs to the role's own."""
    return name if runner == "opencode" or split_model(name)[0] != "opencode" else f"{runner}:{name}"


def provider_of(name):
    """Who gets what a model is sent: OpenCode's provider, such as github-copilot, or the program with a sign-in of its own."""
    runner, model = split_model(name)
    return model.split("/", 1)[0] if runner == "opencode" else runner


def reachable(cfg):
    """(setting, model, needed) for every model a task can reach. `needed` is False for one that runs only when a task asks
    for its tier by name, so nothing has to be installed for it."""
    out = [("roles.reviewer.models" if tier == "review" else f"roles.coder.tiers.{tier}", m, tier in ORDINARY)
           for tier, models in cfg["tiers"].items() for m in models]
    out += [("roles.coder.models (OpenCode's small jobs)", cfg["helper_model"], True)] * bool(cfg["helper_model"])
    out += [(f"roles.{role}.models", m, True) for role, models in (("final", cfg["final_models"]), ("planner", cfg["planner"]))
            for m in models]
    out += [("roles.learner.models", cfg["learner"], True)] * bool(cfg["learner"])
    if cfg["unblock_attempts"]:
        out.append(("unblock_model", with_harness(cfg["unblock_model"], cfg["final"]["harness"]), True))
    out += [(f"{part}.{name}.models", m, True) for part, given in (("roles", cfg["reviewers"]), ("task_types", cfg["task_types"]))
            for name, one in given.items() for m in one["models"]]
    return list(dict.fromkeys(out))


def check_provider(cfg, name):
    """Raises RuntimeError for a model that `providers` leaves out. Asked right before each model starts."""
    if cfg.get("providers") and provider_of(name) not in cfg["providers"]:
        raise RuntimeError(f"{name} is not started: providers in the settings allows only {', '.join(cfg['providers'])}")


def opencode_limits(cfg):
    """The same limit in OpenCode's own settings, for what it starts by itself."""
    names = [p for p in cfg.get("providers") or [] if p not in HARNESSES]
    return {"enabled_providers": names} if names else {}


def _models(where, value, harness="opencode"):
    """The model names of a role, each with its harness in front unless that is OpenCode."""
    if not isinstance(value, list) or not value or not all(isinstance(m, str) and MODEL_NAME.fullmatch(m) for m in value):
        raise ValueError(f"{PATH}: {where} must be a list of model names")
    return [m if harness == "opencode" or m.split(":", 1)[0] in HARNESSES else f"{harness}:{m}" for m in value]


def _mapping(where, value):
    if value is not None and not isinstance(value, dict):
        raise ValueError(f"{PATH}: {where} must be a list of settings, each with a name")
    return value or {}


def _unknown(user):
    """A line for each setting AgentOps does not know: a misspelled one would otherwise do nothing, silently."""
    found = []

    def check(where, given, known):
        for key in given if isinstance(given, dict) else ():
            if key not in known:
                near = difflib.get_close_matches(str(key), known, 1)
                found.append(f"unknown setting {where}{key}" + (f": did you mean {near[0]}?" if near else ": it does nothing"))

    names = lambda value: value if isinstance(value, dict) else {}       # a wrong kind of value is refused later
    check("", user, KNOWN[""])
    roles = names(user.get("roles"))
    for name, role in roles.items():
        if name in ROLES or (isinstance(role, dict) and role.get("kind") == "review"):
            check(f"roles.{name}.", role, KNOWN["roles.*"] + KNOWN.get(f"roles.{name}", ()) + ("kind",) * (name not in ROLES))
        else:
            near = difflib.get_close_matches(str(name), list(ROLES), 1)
            found.append(f"unknown role roles.{name}: " + (f"did you mean {near[0]}? " if near else "")
                         + "A reviewer of your own needs kind: review")
    for name, task in names(user.get("task_types")).items():
        check(f"task_types.{name}.", task, KNOWN["task_types.*"])
    for part in ("limits", "azure_devops", "skills", "timeline"):
        check(f"{part}.", user.get(part), KNOWN[part])
    return found


def _extras(role, value):
    where = role if "." in role else f"roles.{role}"
    lists = {key: value.get(key) or [] for key in ("skills", "knowledge", "knowledge_bases")}
    for key, items in lists.items():
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ValueError(f"{PATH}: {where}.{key} must be a list of names")
    lists["tools"] = value.get("tools") or {}
    if not isinstance(lists["tools"], dict) or not all(isinstance(t, dict) for t in lists["tools"].values()):
        raise ValueError(f"{PATH}: {where}.tools must be MCP servers by name, as in OpenCode's settings")
    if lists["tools"] and role not in ("coder", "reviewer") and "." not in role:
        raise ValueError(f"{PATH}: {where} takes no tools: it only reads")
    if "." not in role:                  # a task type's own instructions are already in its prompt
        lists["instructions"] = value.get("instructions") or ""
        if not isinstance(lists["instructions"], str):
            raise ValueError(f"{PATH}: {where}.instructions must be text")
    return lists


def _mcp_servers(user):
    if not isinstance(user or {}, dict):
        raise ValueError(f"{PATH}: mcp_servers must be servers by name")
    servers = {}
    for name, entry in (user or {}).items():
        if not isinstance(name, str) or not SERVER_NAME.fullmatch(name):
            raise ValueError(f"{PATH}: mcp_servers.{name}: use a lower-case name with no underscore")
        if not isinstance(entry, dict):
            raise ValueError(f"{PATH}: mcp_servers.{name} must be a mapping, as in OpenCode's settings")
        allow = entry.get("allow") or []
        if not isinstance(allow, list) or not all(
                isinstance(a, str) and TOOL_NAME.fullmatch(a) and a.strip("*") for a in allow):
            raise ValueError(f"{PATH}: mcp_servers.{name}.allow must be tool names, optionally with * (not * alone)")
        servers[name] = {"entry": {k: v for k, v in entry.items() if k != "allow"}, "allow": allow}
        if "from" in entry:                      # described in OpenCode or Claude Code already
            if entry["from"] not in own_servers.SOURCES:
                raise ValueError(f"{PATH}: mcp_servers.{name}.from must be opencode or claude-code")
            if set(entry) - {"from", "allow"}:
                raise ValueError(f"{PATH}: mcp_servers.{name} only takes from and allow: the rest is read from {own_servers.SOURCES[entry['from']]}")
            found = own_servers.entry(entry["from"], name)
            servers[name] = {"entry": found or {}, "allow": allow if found else [], "from": entry["from"], "gone": not found}
    return servers


def mcp_for(cfg, kind):
    """The servers a task type may use, and the tool permissions it gets: f"{server}_{tool pattern}"."""
    servers, allowed = {}, []
    for name in (cfg["task_types"].get(kind) or {}).get("mcp") or []:
        server = cfg["mcp_servers"][name]
        if not server["allow"]:
            continue
        servers[name] = server["entry"]
        allowed += [f"{name}_{pattern}" for pattern in server["allow"]]
    return servers, allowed


def _repos(user):
    """name -> {"path", "tasks"} with absolute paths; <path>/tasks unless the entry sets tasks."""
    if not user:
        return {}
    if not isinstance(user, dict):
        raise ValueError(f"{PATH}: repos must be names, each with a path or a path and a tasks folder")
    out = {}
    for name, value in user.items():
        if not isinstance(name, str):
            raise ValueError(f"{PATH}: repos names must be strings")
        if isinstance(value, str):
            value = {"path": value}
        if (not isinstance(value, dict) or not isinstance(value.get("path"), str)
                or not set(value) <= {"path", "tasks", "settings"} or not isinstance(value.get("tasks", ""), str)):
            raise ValueError(f"{PATH}: repos.{name}: use a path, or path, tasks and settings")
        own = _mapping(f"repos.{name}.settings", value.get("settings"))
        if not set(own) <= set(PER_PROJECT):
            raise ValueError(f"{PATH}: repos.{name}.settings can only hold {', '.join(PER_PROJECT)}")
        path = os.path.abspath(value["path"])
        tasks = os.path.abspath(value.get("tasks") or os.path.join(path, "tasks"))
        out[name] = {"path": path, "tasks": tasks}
    seen = {}
    for name, entry in out.items():
        folder = os.path.normcase(entry["tasks"])
        for other, taken in seen.items():
            if folder == taken or folder.startswith(taken + os.sep) or taken.startswith(folder + os.sep):
                raise ValueError(f"{PATH}: repos.{name} and repos.{other} share a tasks folder")
        seen[name] = folder
    return out


def _task_types(user, cfg):
    types = {name: {"description": d, "instructions": i} for name, (d, i) in TASK_TYPES.items()}
    for name, value in (user or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", str(name)) or name == "development" or not isinstance(value or {}, dict):
            raise ValueError(f"{PATH}: task_types.{name}: use a short lower-case name other than development")
        types.setdefault(name, {"description": name, "instructions": ""}).update(value or {})
    for name, task in types.items():
        task["models"] = (_models(f"task_types.{name}.models", task["models"]) if "models" in task
                          else cfg["tiers"]["cheap"])
        tools = task.pop("tools", None) or []
        if not isinstance(tools, list):
            raise ValueError(f"{PATH}: task_types.{name}.tools must be a list of registered server names")
        for tool in tools:
            if not isinstance(tool, str) or tool not in cfg["mcp_servers"]:
                raise ValueError(f"{PATH}: task_types.{name}.tools names a server that is not registered: {tool}")
        if tools and any(split_model(m)[0] != "opencode" for m in task["models"]):
            raise ValueError(f"{PATH}: task_types.{name} uses MCP servers, whose allow list only OpenCode models keep to")
        task["mcp"] = tools
        task["extra"] = _extras(f"task_types.{name}", task)
    return types


def _unblock(user, cfg):
    attempts = user.get("unblock_attempts", 2)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 0 <= attempts <= 3:
        raise ValueError(f"{PATH}: unblock_attempts must be a whole number from 0 to 3")
    cfg["unblock_attempts"] = attempts
    default = "sonnet" if cfg["final"]["harness"] == "claude-code" else cfg["final"]["model"]     # same harness
    model = user.get("unblock_model", default)
    if not isinstance(model, str) or not model.strip():
        raise ValueError(f"{PATH}: unblock_model must be a non-empty string")
    cfg["unblock_model"] = model.strip()


def _providers(where, value):
    if not isinstance(value, list) or not value or not all(isinstance(p, str) and re.fullmatch(r"[\w.-]+", p) for p in value):
        raise ValueError(f"{PATH}: {where} must be a list of names, such as [github-copilot]")
    return value


def _keep_to_providers(user, cfg):
    """Takes the built-in models that `providers` leaves out away, and refuses a role that has only such a model."""
    only = cfg["providers"] = _providers("providers", user["providers"]) if "providers" in user else []
    if not only:
        return
    named = _mapping("roles.coder.tiers", _mapping("roles.coder", (user.get("roles") or {}).get("coder")).get("tiers"))
    for tier in [t for t in cfg["tiers"] if t not in ORDINARY and t not in named]:
        cfg["tiers"][tier] = [m for m in cfg["tiers"][tier] if provider_of(m) in only]
        if not cfg["tiers"][tier]:
            del cfg["tiers"][tier]
    if cfg["helper_model"] and provider_of(cfg["helper_model"]) not in only:
        cfg["helper_model"] = next((m for m in reversed(cfg["tiers"]["cheap"]) if split_model(m)[0] == "opencode"), "")
    wrong = [f"{setting} ({m})" for setting, m, _ in reachable(cfg) if provider_of(m) not in only]
    if wrong:
        raise ValueError(f"{PATH}: providers allows only {', '.join(only)}, so give these other models: {', '.join(wrong)}")


def _number(where, value, low, high, kind=int):
    if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else int) or not low <= value <= high:
        raise ValueError(f"{PATH}: {where} must be a {'number' if kind is float else 'whole number'} from {low} to {high}")
    return value


def _flag(where, value):
    if not isinstance(value, bool):
        raise ValueError(f"{PATH}: {where} must be true or false")
    return value


def _limits(user):
    given = _mapping("limits", user.get("limits"))
    return {"stop_at_budget": _flag("limits.stop_at_budget", given.get("stop_at_budget", False)),
            **{key: _number(f"limits.{key}", given.get(key, default), low, high) for key, (default, low, high) in NUMBERS.items()}}


def _timeline(user):
    given, out = _mapping("timeline", user.get("timeline")), {}
    for key, looks in LOOKS.items():
        out[key] = given.get(key, looks[0])
        if out[key] not in looks:
            raise ValueError(f"{PATH}: timeline.{key} must be {', '.join(looks[:-1])} or {looks[-1]}")
    return out


def _offer(user):
    """The skills the planner may choose from, name -> when to use it ("" takes the skill's own description), and the
    folders of the user's own that the dashboard's search looks in."""
    given = _mapping("skills", user.get("skills"))
    offer, folders = _mapping("skills.offer", given.get("offer")), given.get("folders") or []
    for name, text in offer.items():
        if not isinstance(name, str) or not SKILL_NAME.fullmatch(name) or not isinstance(text or "", str):
            raise ValueError(f"{PATH}: skills.offer must be skill names, each with when to use it or nothing")
    if not isinstance(folders, list) or not all(isinstance(f, str) and os.path.isabs(os.path.expanduser(f)) for f in folders):
        raise ValueError(f"{PATH}: skills.folders must be a list of full paths")
    return {name: text or "" for name, text in offer.items()}, folders


def _merge(base, over):
    """`over` laid on `base`: settings inside settings are merged, everything else (lists too) is replaced."""
    out = dict(base)
    for key, value in over.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def project_of(path, repos):
    """The repos: name of the repository a path is in (its worktrees are inside it), or None."""
    path = os.path.normcase(os.path.realpath(path)) + os.sep
    inside = [(len(entry["path"]), name) for name, entry in repos.items()
              if path.startswith(os.path.normcase(os.path.realpath(entry["path"])).rstrip(os.sep) + os.sep)]
    return max(inside)[1] if inside else None


def use(path):
    """Makes this process and the ones it starts use the settings of the repository `path` is in."""
    os.environ.pop(PROJECT, None)
    try:
        name = project_of(path, load()["repos"]) if path else None
    except (ValueError, OSError):        # the caller's own load() reports what is wrong with the file
        return None
    if name:
        os.environ[PROJECT] = name
    return name


def _roles(user, cfg):
    roles = _mapping("roles", user.get("roles"))
    harness = {}
    for name, value in roles.items():
        role = _mapping(f"roles.{name}", value)
        harness[name] = role.get("harness", ROLES.get(name, "opencode"))
        if harness[name] not in HARNESSES:
            raise ValueError(f"{PATH}: roles.{name}.harness must be one of {', '.join(HARNESSES)}")
        if "harness" in role and harness[name] != ROLES.get(name, "opencode") and not role.get("models"):
            raise ValueError(f"{PATH}: roles.{name} needs models when its harness is {harness[name]}")
    read = lambda name: _models(f"roles.{name}.models", roles[name]["models"], harness[name])
    coder, reviewer, final, planner, learner = (roles.get(k) or {} for k in ("coder", "reviewer", "final", "planner", "learner"))
    if "models" in coder:                # one list for every ordinary tier; "tiers" below can still name others
        models = read("coder")
        cfg["tiers"].update(free=models, cheap=models, strong=models)
        helpers = [m for m in models if split_model(m)[0] == "opencode"]
        cfg["helper_model"] = helpers[-1] if helpers else ""         # OpenCode's own small jobs, such as session titles
    for tier, models in _mapping("roles.coder.tiers", coder.get("tiers")).items():
        cfg["tiers"][tier] = _models(f"roles.coder.tiers.{tier}", models, harness["coder"])
    if "models" in reviewer:
        cfg["tiers"]["review"] = read("reviewer")
    if final:
        names = read("final") if "models" in final else ["claude-code:opus"]
        cfg["final_models"] = names
        cfg["final"] = dict(zip(("harness", "model"), split_model(names[0])))
    cfg["planner"] = read("planner") if "models" in planner else cfg["final_models"]
    if learner:
        if "models" not in learner:
            raise ValueError(f"{PATH}: roles.learner needs models")
        cfg["learner"] = read("learner")[0]
    cfg["ponytail"] = _flag("roles.coder.ponytail", coder.get("ponytail", True))
    cfg["escalate"] = _flag("roles.coder.escalate", coder.get("escalate", True))
    cfg["extras"] = {r: _extras(r, roles.get(r) or {}) for r in ROLES}
    for role, tiers in (("coder", [t for t in cfg["tiers"] if t != "review"]), ("reviewer", ["review"])):
        if cfg["extras"][role]["tools"] and any(split_model(m)[0] != "opencode" for t in tiers for m in cfg["tiers"][t]):
            raise ValueError(f"{PATH}: roles.{role}.tools only work with OpenCode models")
    cfg["reviewers"] = {}                # reviewers of the user's own, beside the built-in one
    for name, role in roles.items():
        if name in ROLES or (role or {}).get("kind") != "review":
            continue
        if not re.fullmatch(r"[a-z][a-z0-9-]*", str(name)):
            raise ValueError(f"{PATH}: roles.{name}: use a short lower-case name")
        extra = _extras(name, role)
        if not extra["instructions"].strip():
            raise ValueError(f"{PATH}: roles.{name} needs instructions: what this reviewer looks for")
        cfg["reviewers"][name] = {"models": read(name) if "models" in role else cfg["tiers"]["review"], "extra": extra}


def _read():
    """The settings file as a mapping, or {} when there is none."""
    if not os.path.isfile(PATH):
        return {}
    with open(PATH, encoding="utf-8") as f:
        return parse(f.read())


def parse(text):
    import yaml                      # only needed once there is a settings file
    try:
        user = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        # the error's own text quotes the line, which can hold a token: say only what is wrong and where
        mark, what = getattr(exc, "problem_mark", None), re.sub(r"'[^']{2,}'", "a value", getattr(exc, "problem", None) or "unreadable text")
        raise ValueError(f"{PATH} is not valid YAML: {what}" + (f", line {mark.line + 1}" if mark else "")) from None
    return _mapping("the file", user)


def load(project=None, text=None):
    """The settings; with a repos: name (or AGENTOPS_PROJECT), that repository's own `settings` are laid on top.
    `text` is a settings file that is not saved yet, to see whether it would work."""
    with open(os.path.join(HERE, "models.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.update(final={"harness": "claude-code", "model": "opus"}, final_models=["claude-code:opus"], budget=2.50,
               learner="", project=None)
    user = _read() if text is None else parse(text)
    cfg["warnings"] = _unknown(user)
    cfg["repos"] = _repos(user.get("repos"))
    for name in cfg["repos"]:
        own = (user["repos"][name] or {}).get("settings") if isinstance(user["repos"][name], dict) else None
        cfg["warnings"] += [f"repos.{name}.settings: {w}" for w in _unknown(own or {})]
        if own and name == (project if project is not None else os.environ.get(PROJECT)):
            wider = [p for p in _providers(f"repos.{name}.settings.providers", own.get("providers", ["-"])) if p != "-"
                     and p not in _providers("providers", user.get("providers", [p]))]
            if wider:
                raise ValueError(f"{PATH}: repos.{name}.settings.providers can only leave providers out: "
                                 f"{', '.join(wider)} is not in the general list")
            user, cfg["project"] = _merge(user, own), name
    _roles(user, cfg)
    _unblock(user, cfg)
    bases = user.get("knowledge_bases") or {}
    if not isinstance(bases, dict) or not all(isinstance(v, str) for v in bases.values()):
        raise ValueError(f"{PATH}: knowledge_bases must be names, each with the path to its index file")
    cfg["knowledge_bases"] = bases
    cfg["offer"], cfg["skill_folders"] = _offer(user)
    cfg["mcp_servers"] = _mcp_servers(user.get("mcp_servers"))
    cfg["warnings"] += [f"mcp_servers.{name}: {own_servers.SOURCES[s['from']]} has no such server any more, so nothing can use it"
                        for name, s in cfg["mcp_servers"].items() if s.get("gone")]
    cfg["task_types"] = _task_types(user.get("task_types"), cfg)
    _keep_to_providers(user, cfg)
    cfg["pull_requests"] = user.get("pull_requests", "ask")
    if cfg["pull_requests"] not in ("ask", "auto"):
        raise ValueError(f"{PATH}: pull_requests must be ask or auto")
    cfg["questions"] = user.get("questions", "important")
    if cfg["questions"] not in decisions.LEVELS:
        raise ValueError(f"{PATH}: questions must be all, important or stuck")
    cfg["azure_token"] = str(_mapping("azure_devops", user.get("azure_devops")).get("token") or "").strip()
    cfg["limits"], cfg["timeline"] = _limits(user), _timeline(user)
    cfg["budget"] = float(os.environ.get("AGENTOPS_DAILY_BUDGET")
                          or _number("limits.openrouter_daily_usd", _mapping("limits", user.get("limits")).get("openrouter_daily_usd", cfg["budget"]), 0, 1e6, float))
    return cfg


MISSING = object()


def _at(data, path):
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return MISSING
        data = data[key]
    return data


def _origin(own, general, *paths):
    """Where the first of `paths` that the effective settings set comes from: a repository's own setting beats a general one."""
    if any(_at(own, path) is not MISSING for path in paths):
        return "this repository"
    if any(_at(general, path) is not MISSING for path in paths):
        return "your settings"
    return "built in"


def _rows(cfg, general, own):
    """The settings the dashboard shows of one effective configuration, each with its value and source."""
    rows = []

    def add(setting, value, *paths):
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        elif isinstance(value, bool):
            value = "true" if value else "false"
        rows.append({"setting": setting, "value": str(value), "source": _origin(own, general, *paths)})

    def names_tier(source, tier):
        named = _at(source, ("roles", "coder", "tiers"))
        return isinstance(named, dict) and tier in named

    def anywhere(*path):
        return _at(own, path) is not MISSING or _at(general, path) is not MISSING

    def review_sources(role=None):
        """Where a review model comes from: the role's own models, else the reviewer's, else the coder's review tier."""
        if role and anywhere("roles", role, "models"):
            return [("roles", role, "models"), ("roles", role, "harness")]
        if anywhere("roles", "reviewer", "models"):
            return [("roles", "reviewer", "models"), ("roles", "reviewer", "harness")]
        if anywhere("roles", "coder", "tiers", "review"):
            return [("roles", "coder", "tiers", "review"), ("roles", "coder", "harness")]
        return []

    for tier, models in cfg["tiers"].items():
        if tier == "review":
            continue
        paths = [("roles", "coder", "tiers", tier)]
        if tier in ("free", "cheap", "strong") or names_tier(own, tier) or names_tier(general, tier):
            paths.append(("roles", "coder", "harness"))
        if tier in ("free", "cheap", "strong"):
            paths.append(("roles", "coder", "models"))
        add(f"roles.coder.tiers.{tier}", models, *paths)
    add("roles.reviewer.models", cfg["tiers"]["review"], *review_sources())
    add("roles.final.models", cfg["final_models"], ("roles", "final", "models"), ("roles", "final", "harness"))
    add("roles.planner.models", cfg["planner"], ("roles", "planner", "models"), ("roles", "planner", "harness"),
        ("roles", "final", "models"), ("roles", "final", "harness"))
    add("roles.learner.models", cfg["learner"], ("roles", "learner", "models"), ("roles", "learner", "harness"))
    for name, reviewer in cfg["reviewers"].items():
        add(f"roles.{name}.models", reviewer["models"], *review_sources(name))
    for name, task in cfg["task_types"].items():
        add(f"task_types.{name}.models", task["models"], ("task_types", name, "models"),
            ("roles", "coder", "tiers", "cheap"), ("roles", "coder", "models"), ("roles", "coder", "harness"))
    add("roles.coder.ponytail", cfg["ponytail"], ("roles", "coder", "ponytail"))
    add("roles.coder.escalate", cfg["escalate"], ("roles", "coder", "escalate"))
    add("pull_requests", cfg["pull_requests"], ("pull_requests",))
    add("questions", cfg["questions"], ("questions",))
    add("unblock_attempts", cfg["unblock_attempts"], ("unblock_attempts",))
    follows = [("roles", "final", "models")] if cfg["final"]["harness"] != "claude-code" else []
    add("unblock_model", cfg["unblock_model"], ("unblock_model",), *follows)
    rows.append({"setting": "limits.openrouter_daily_usd", "value": str(cfg["budget"]),
                 "source": ("AGENTOPS_DAILY_BUDGET" if os.environ.get("AGENTOPS_DAILY_BUDGET")
                            else _origin(own, general, ("limits", "openrouter_daily_usd")))})
    for key in ("stop_at_budget", "tasks_per_day", "fix_rounds", "worker_minutes", "stall_seconds"):
        add(f"limits.{key}", cfg["limits"][key], ("limits", key))
    for key, value in cfg["timeline"].items():
        add(f"timeline.{key}", value, ("timeline", key))
    return rows


def settings_rows():
    """The settings in effect and where each comes from, for the general settings and for each repository.

    Returns {"file", "general": [{"setting", "value", "source"}],
             "repos": [{"name", "differs", "rows": [{"setting", "value", "source"}], "all": [...]}]}, where a
    repository's rows start with its path and tasks folder, then only the settings that differ from the general ones,
    and "all" holds every setting as it is there. Only the
    separately named settings leave here, never the whole file: it can hold secrets under azure_devops,
    mcp_servers and a role's tools."""
    general = _read()
    cfg = load("")
    rows = _rows(cfg, general, {})
    values = {r["setting"]: r["value"] for r in rows}
    repos = []
    for name, entry in cfg["repos"].items():
        raw = (general.get("repos") or {}).get(name) if isinstance(general.get("repos"), dict) else None
        own = (raw.get("settings") or {}) if isinstance(raw, dict) else {}
        if not isinstance(own, dict):
            own = {}
        every = _rows(load(name), general, own)
        changed = [r for r in every if values.get(r["setting"]) != r["value"]]
        paths = [{"setting": "path", "value": entry["path"], "source": "your settings"},
                 {"setting": "tasks", "value": entry["tasks"], "source": "your settings"}]
        repos.append({"name": name, "differs": bool(changed), "rows": paths + changed, "all": every})
    return {"file": PATH, "general": rows, "repos": repos}
