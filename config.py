"""Settings: models.json, with ~/.agentops/config.yaml (config.example.yaml) laid over it. The file is read only from
the user's home folder, never from a repository. The one secret it may hold is the Azure DevOps token."""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(os.path.expanduser("~"), ".agentops", "config.yaml")
MODEL_NAME = re.compile(r"[\w.~:@-]+(/[\w.~:@-]+)*")     # a name reaches cmd.exe, so nothing else gets in
TASK_TYPES = {                   # besides "development", which is loop.py. The settings file can change or add to these
    "support": ("help with a problem or question about how something works or should be done",
                "Find the answer in the documentation first, then the code. Give the steps to take, in order."),
    "investigation": ("find out why something happens, without changing anything",
                      "Report what you found, the evidence for it, the most likely cause, how sure you are and what "
                      "to check next."),
}
HARNESSES = {"coder": ("opencode",), "reviewer": ("opencode",), "final": ("claude-code", "opencode")}


def _models(where, value):
    if not isinstance(value, list) or not value or not all(isinstance(m, str) and MODEL_NAME.fullmatch(m) for m in value):
        raise ValueError(f"{PATH}: {where} must be a list of model names")
    return value


def _extras(role, value):
    where = role if "." in role else f"roles.{role}"
    lists = {key: value.get(key) or [] for key in ("skills", "knowledge", "knowledge_bases")}
    for key, items in lists.items():
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            raise ValueError(f"{PATH}: {where}.{key} must be a list of names")
    lists["tools"] = value.get("tools") or {}
    if not isinstance(lists["tools"], dict) or not all(isinstance(t, dict) for t in lists["tools"].values()):
        raise ValueError(f"{PATH}: {where}.tools must be MCP servers by name, as in OpenCode's settings")
    if role == "final" and lists["tools"]:
        raise ValueError(f"{PATH}: roles.final takes no tools: the final review only reads")
    return lists


def _task_types(user, cfg):
    types = {name: {"description": d, "instructions": i} for name, (d, i) in TASK_TYPES.items()}
    for name, value in (user or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", str(name)) or name == "development" or not isinstance(value or {}, dict):
            raise ValueError(f"{PATH}: task_types.{name}: use a short lower-case name other than development")
        types.setdefault(name, {"description": name, "instructions": ""}).update(value or {})
    for name, task in types.items():
        task["models"] = (_models(f"task_types.{name}.models", task["models"]) if "models" in task
                          else cfg["tiers"]["cheap"])
        task["extra"] = _extras(f"task_types.{name}", task)
        if task["extra"]["tools"]:
            raise ValueError(f"{PATH}: task_types.{name} takes no tools: these tasks only read")
    return types


def load():
    with open(os.path.join(HERE, "models.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.update(final={"harness": "claude-code", "model": "opus"}, budget=2.50, pull_requests="ask", azure_token="", learner="", knowledge_bases={}, extras={r: _extras(r, {}) for r in HARNESSES})
    if not os.path.isfile(PATH):
        cfg["task_types"] = _task_types({}, cfg)
        return cfg
    import yaml                          # only needed once there is a settings file
    with open(PATH, encoding="utf-8") as f:
        user = yaml.safe_load(f) or {}
    roles = user.get("roles") or {}
    for name, supported in HARNESSES.items():
        harness = (roles.get(name) or {}).get("harness", supported[0])
        if harness not in supported:
            raise ValueError(f"{PATH}: roles.{name}.harness must be one of {', '.join(supported)}")
    coder, reviewer, final = (roles.get(k) or {} for k in ("coder", "reviewer", "final"))
    if "models" in coder:                # one list for every ordinary tier; "tiers" below can still name others
        models = _models("roles.coder.models", coder["models"])
        cfg["tiers"].update(free=models, cheap=models, strong=models)
        cfg["helper_model"] = models[-1]
    for tier, models in (coder.get("tiers") or {}).items():
        cfg["tiers"][tier] = _models(f"roles.coder.tiers.{tier}", models)
    if "models" in reviewer:
        cfg["tiers"]["review"] = _models("roles.reviewer.models", reviewer["models"])
    if final:
        harness = final.get("harness", "claude-code")
        if harness == "opencode" and "models" not in final:
            raise ValueError(f"{PATH}: roles.final needs models when its harness is opencode")
        cfg["final"] = {"harness": harness, "model": _models("roles.final.models", final.get("models", ["opus"]))[0]}
    learner = roles.get("learner") or {}
    if learner:
        if learner.get("harness", "opencode") != "opencode":
            raise ValueError(f"{PATH}: roles.learner.harness must be opencode")
        cfg["learner"] = _models("roles.learner.models", learner.get("models"))[0]
    cfg["extras"] = {r: _extras(r, roles.get(r) or {}) for r in HARNESSES}
    bases = user.get("knowledge_bases") or {}
    if not isinstance(bases, dict) or not all(isinstance(v, str) for v in bases.values()):
        raise ValueError(f"{PATH}: knowledge_bases must be names, each with the path to its index file")
    cfg["knowledge_bases"] = bases
    cfg["task_types"] = _task_types(user.get("task_types"), cfg)
    cfg["pull_requests"] = user.get("pull_requests", "ask")
    if cfg["pull_requests"] not in ("ask", "auto"):
        raise ValueError(f"{PATH}: pull_requests must be ask or auto")
    cfg["azure_token"] = str((user.get("azure_devops") or {}).get("token") or "").strip()
    cfg["budget"] = float((user.get("limits") or {}).get("openrouter_daily_usd", cfg["budget"]))
    return cfg
