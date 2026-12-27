"""Small changes to a YAML text that leave every other line, comment and blank line as it was."""
import copy

import yaml


def _compose(text):
    return yaml.compose(text, Loader=yaml.SafeLoader)


def inline(value):
    """A value on one line, safe after a key and inside braces."""
    return yaml.safe_dump([value], default_flow_style=True, width=float("inf"), allow_unicode=True, sort_keys=False).strip()[1:-1]


def _block(path, value, indent):
    """Lines for the keys of `path` below each other, with `value` at the end."""
    pad = " " * indent
    if len(path) > 1:
        return [f"{pad}{inline(path[0])}:", *_block(path[1:], value, indent + 2)]
    if isinstance(value, dict) and value:
        return [f"{pad}{inline(path[0])}:", *(line for k, v in value.items() for line in _block([k], v, indent + 2))]
    return [f"{pad}{inline(path[0])}:" + ("" if value is None else " " + inline(value))]


def _empty(node):
    return isinstance(node, yaml.ScalarNode) and node.start_mark.index == node.end_mark.index


def _last_line(key, value):
    """The last line that belongs to a key: a block's own end mark also covers the comments after it."""
    if _empty(value):
        return key.end_mark.line
    if isinstance(value, yaml.MappingNode) and not value.flow_style and value.value:
        return _last_line(*value.value[-1])
    if isinstance(value, yaml.SequenceNode) and not value.flow_style and value.value:
        return _last_line(value.value[-1], value.value[-1])
    end = value.end_mark
    return end.line - 1 if end.column == 0 and end.line > value.start_mark.line else end.line


def _walk(root, path):
    """The (key, value) nodes along a path, as far as it exists."""
    found, node = [], root
    for part in path:
        pair = next(((k, v) for k, v in node.value if k.value == str(part)), None) if isinstance(node, yaml.MappingNode) else None
        if not pair:
            break
        found.append(pair)
        node = pair[1]
    return found


def _at(data, path):
    for part in path:
        data = data[part]
    return data


def _inside_braces(text, pairs, path, change):
    """A mapping written as {a: b} is written anew, from the outermost braces."""
    depth = next(i for i, (_, v) in enumerate(pairs, 1) if getattr(v, "flow_style", False))
    data = {path[depth - 1]: copy.deepcopy(_at(yaml.safe_load(text), path[:depth]))}
    change(data, path[depth - 1:])
    node = pairs[depth - 1][1]
    return text[:node.start_mark.index] + inline(data[path[depth - 1]]) + text[node.end_mark.index:]


def assign(data, path, value):
    """What put() does, on plain data."""
    for part in path[:-1]:
        if data.get(part) is None:
            data[part] = {}
        data = data[part]
    data[path[-1]] = value


def remove(data, path):
    """What drop() does, on plain data: a mapping left empty goes too."""
    if len(path) > 1:
        remove(data[path[0]], path[1:])
        if data[path[0]]:
            return
    del data[path[0]]


def put(text, path, value):
    """Sets the key at `path`, adding the keys above it that are missing."""
    path, root = list(path), _compose(text)
    if text and not text.endswith("\n"):
        text += "\n"
    lines = text.split("\n")
    if root is None or _empty(root):
        return text + "\n".join(_block(path, value, 0)) + "\n"
    if getattr(root, "flow_style", False):
        data = yaml.safe_load(text)
        assign(data, path, value)
        return text[:root.start_mark.index] + inline(data) + text[root.end_mark.index:]
    pairs = _walk(root, path)
    if any(getattr(v, "flow_style", False) and isinstance(v, yaml.MappingNode) for _, v in pairs[:len(path) - 1]):
        return _inside_braces(text, pairs, path, lambda data, rest: assign(data, rest, value))
    if len(pairs) < len(path):
        if pairs and _empty(pairs[-1][1]):                           # "key:" with nothing below it yet
            key = pairs[-1][0]
            at, indent = key.end_mark.line + 1, key.start_mark.column + 2
        else:
            node = pairs[-1][1] if pairs else root
            at, indent = _last_line(*node.value[-1]) + 1, node.value[0][0].start_mark.column
        lines[at:at] = _block(path[len(pairs):], value, indent)
        return "\n".join(lines)
    key, old = pairs[-1]
    if isinstance(old, yaml.SequenceNode) and not old.flow_style and isinstance(value, list) and value:
        kept = {item.value: lines[item.start_mark.line] for item in old.value if isinstance(item, yaml.ScalarNode)}
        pad = " " * old.start_mark.column
        lines[old.start_mark.line:_last_line(key, old) + 1] = [kept.get(item) or f"{pad}- {inline(item)}" for item in value]
        return "\n".join(lines)
    after = text.index(":", key.end_mark.index) + 1
    if isinstance(value, dict) and value or (not isinstance(old, yaml.ScalarNode) and not old.flow_style):
        new = [] if not (isinstance(value, dict) and value) else _block([path[-1]], value, key.start_mark.column)[1:]
        first, last = key.end_mark.line + 1, _last_line(key, old) + 1
        head = text[text.rfind("\n", 0, key.start_mark.index) + 1:after]
        end = old.end_mark.index if old.start_mark.line == key.end_mark.line else after
        rest = text[end:text.index("\n", end)]
        return "\n".join([*lines[:first - 1], head + ("" if new else " " + inline(value)) + rest, *new, *lines[last:]])
    if _empty(old):
        return text[:after] + ("" if value is None else " " + inline(value)) + text[after:]
    return text[:old.start_mark.index] + inline(value) + text[old.end_mark.index:]


def drop(text, path):
    """Takes the key at `path` out, and the keys above it that hold nothing else."""
    path = list(path)
    pairs = _walk(_compose(text), path)
    if len(pairs) < len(path):
        raise ValueError(f"{'.'.join(map(str, path))} is not in the file")
    if any(getattr(v, "flow_style", False) and isinstance(v, yaml.MappingNode) for _, v in pairs[:-1]):
        depth = next(i for i, (_, v) in enumerate(pairs, 1) if getattr(v, "flow_style", False))
        if all(len(v.value) == 1 for _, v in pairs[depth - 1:-1]):
            return drop(text, path[:depth])
        return _inside_braces(text, pairs, path, remove)
    while len(pairs) > 1 and len(pairs[-2][1].value) == 1:
        pairs.pop()
    lines = text.split("\n")
    del lines[pairs[-1][0].start_mark.line:_last_line(*pairs[-1]) + 1]
    return "\n".join(lines)
