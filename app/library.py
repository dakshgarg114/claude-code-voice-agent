"""Agents & Skills library (round 2, R5): the workspace's agent types (.claude/agents/<id>.md) and
skills (.claude/skills/<id>/SKILL.md). Pure functions taking the workspace root; they raise
ValueError / FileExistsError / FileNotFoundError with a user-readable message.

Disabled items live in a `disabled/` subfolder with a `.disabled` suffix on the markdown file
(`.claude/agents/disabled/<id>.md.disabled`, `.claude/skills/disabled/<id>/SKILL.md.disabled`):
Claude Code scans `.claude/agents/` recursively for *.md, so a plain move would leave them active.
Nothing outside `.claude/agents/` and `.claude/skills/` can be touched.
"""

import json
import re
import shutil
from pathlib import Path

KINDS = ("agent", "skill")
DIRS = {"agent": ".claude/agents", "skill": ".claude/skills"}
OFF = ".disabled"
DEFAULT_TOOLS = ["Read", "Grep", "Glob"]
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TOOL = re.compile(r"^[A-Za-z0-9_*:.()\- ]{1,100}$")


def _mac_trash(path: Path):
    """Move a file or folder to the macOS Trash."""
    from Foundation import NSURL, NSFileManager

    url = NSURL.fileURLWithPath_(str(path))
    ok, _res, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(url, None, None)
    if not ok:
        raise OSError(f"Couldn't move it to the Trash: {err}")


TRASH = _mac_trash   # tests replace this so nothing lands in the real Trash


# ------------------------------------------------------------------ frontmatter

def parse_frontmatter(text: str):
    """Split '---\\nkey: value\\n---\\nbody'. Hand-parsed (no PyYAML in the app bundle): scalars,
    quoted strings, `key: [a, b]`, `- item` lists and `|` / `>` blocks. Returns (meta, body)."""
    lines = (text or "").lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text or ""
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text
    meta, key, block = {}, None, None
    for raw in lines[1:end]:
        if block is not None and (raw.startswith((" ", "\t")) or not raw.strip()):
            meta[key] = (meta[key] + ("\n" if block == "|" else " ") + raw.strip()).strip()
            continue
        block = None
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("- ") and key is not None:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_unquote(s[2:].strip()))
            continue
        if ":" not in s:
            continue
        key, _, val = s.partition(":")
        key, val = key.strip(), val.strip()
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            meta[key], block = "", val[0]
        elif val.startswith("[") and val.endswith("]"):
            meta[key] = [_unquote(v.strip()) for v in val[1:-1].split(",") if v.strip()]
        else:
            meta[key] = _unquote(val)
    body = "\n".join(lines[end + 1:]).lstrip("\n")
    return meta, body + "\n" if body and text.endswith("\n") else body


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    return v


def _yaml_str(v: str) -> str:
    """A single-line YAML scalar, double-quoted (JSON style) when plain would be ambiguous."""
    v = " ".join(str(v or "").split())
    if not v or re.search(r":(\s|$)|\s#", v) or v[0] in "-?:,[]{}#&*!|>'\"%@`" \
            or v.lower() in ("true", "false", "null", "yes", "no", "on", "off", "~"):
        return json.dumps(v, ensure_ascii=False)
    return v


def tools_list(v) -> list:
    if isinstance(v, list):
        items = v
    else:
        items = str(v or "").split(",")
    return [str(t).strip() for t in items if str(t).strip()]


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:40].strip("-")


# ------------------------------------------------------------------ paths

def _kind(kind: str) -> str:
    k = (kind or "").strip().lower().rstrip("s")
    if k not in KINDS:
        raise ValueError("kind must be 'agent' or 'skill'.")
    return k


def _base(root: Path, kind: str) -> Path:
    return (Path(root).expanduser().resolve() / DIRS[kind]).resolve()


def _check_id(item_id: str) -> str:
    item_id = (item_id or "").strip()
    if not _ID.match(item_id) or ".." in item_id or item_id.lower() == "disabled":
        raise ValueError(f"Bad name: {item_id!r}.")
    return item_id


def _inside(base: Path, p: Path) -> Path:
    r = p.resolve()
    if base != r and base not in r.parents:
        raise ValueError("Only .claude/agents/ and .claude/skills/ can be changed here.")
    return p


def _paths(root: Path, kind: str, item_id: str, enabled: bool):
    """(thing to move/trash, its markdown file) for one state of an item."""
    base, item_id = _base(root, kind), _check_id(item_id)
    if kind == "agent":
        f = base / f"{item_id}.md" if enabled else base / "disabled" / f"{item_id}.md{OFF}"
        return _inside(base, f), _inside(base, f)
    d = base / item_id if enabled else base / "disabled" / item_id
    return _inside(base, d), _inside(base, d / ("SKILL.md" if enabled else "SKILL.md" + OFF))


def _locate(root: Path, kind: str, item_id: str):
    """-> (enabled, node, md) of an existing item."""
    kind = _kind(kind)
    for enabled in (True, False):
        node, md = _paths(root, kind, item_id, enabled)
        if md.is_file():
            return enabled, node, md
    raise FileNotFoundError(f"No {kind} called {item_id!r}.")


def _exists(root: Path, kind: str, item_id: str) -> bool:
    return any(_paths(root, kind, item_id, e)[0].exists() for e in (True, False))


def resolve(root: Path, kind: str, name: str) -> str:
    """Find an item id from a spoken/typed name: the id, the frontmatter name, or their slugs."""
    kind = _kind(kind)
    want = slugify(name)
    for it in list_items(root)[kind + "s"]:
        if name in (it["id"], it["name"]) or want in (slugify(it["id"]), slugify(it["name"])):
            return it["id"]
    raise FileNotFoundError(f"No {kind} called {name!r}.")


# ------------------------------------------------------------------ read

def _item(root: Path, kind: str, item_id: str, enabled: bool, md: Path) -> dict:
    try:
        meta, _body = parse_frontmatter(md.read_text(errors="replace"))
    except OSError:
        meta = {}
    it = {"kind": kind, "id": item_id, "name": str(meta.get("name") or item_id),
          "description": str(meta.get("description") or ""), "enabled": enabled,
          "path": str(md.relative_to(Path(root).expanduser().resolve()))}
    if kind == "agent":
        it["tools"] = tools_list(meta.get("tools"))   # [] = inherits every tool
    return it


def list_items(root, template=None, builtin=False) -> dict:
    """builtin=True (the sidebar panel, 10.2) also marks CVA's built-in agent types and lists removed ones."""
    root = Path(root).expanduser().resolve()
    out = {"root": str(root), "agents": [], "skills": []}
    a = _base(root, "agent")
    if a.is_dir():
        for f in sorted(a.glob("*.md")):
            if f.is_file() and _ID.match(f.stem):
                out["agents"].append(_item(root, "agent", f.stem, True, f))
        for f in sorted((a / "disabled").glob("*.md" + OFF)):
            stem = f.name[:-len(".md" + OFF)]
            if f.is_file() and _ID.match(stem):
                out["agents"].append(_item(root, "agent", stem, False, f))
    s = _base(root, "skill")
    if s.is_dir():
        for d in sorted(s.iterdir()):
            if d.name != "disabled" and _ID.match(d.name) and (d / "SKILL.md").is_file():
                out["skills"].append(_item(root, "skill", d.name, True, d / "SKILL.md"))
        if (s / "disabled").is_dir():
            for d in sorted((s / "disabled").iterdir()):
                if _ID.match(d.name) and (d / ("SKILL.md" + OFF)).is_file():
                    out["skills"].append(_item(root, "skill", d.name, False, d / ("SKILL.md" + OFF)))
    for k in ("agents", "skills"):
        out[k].sort(key=lambda it: (not it["enabled"], it["id"].lower()))
    if builtin:
        _mark_builtin(root, out, template)
    return out


# ------------------------------------------------------------------ 10.2: CVA's built-in agent types

def _template(template=None) -> Path:
    if template is not None:
        return Path(template)
    from paths import TEMPLATE_DIR
    return TEMPLATE_DIR


def builtin_agents(template=None) -> dict:
    """{id: template file} for the agent types CVA ships in workspace-template/.claude/agents."""
    d = _template(template) / DIRS["agent"]
    return {f.stem: f for f in sorted(d.glob("*.md")) if f.is_file() and _ID.match(f.stem)} if d.is_dir() else {}


def _mark_builtin(root: Path, out: dict, template=None):
    """Mark the workspace's copies of CVA's agent types (builtin, and whether they still match the default);
    list a built-in type that's no longer in the workspace as `missing` so it can be added back."""
    have = {it["id"]: it for it in out["agents"]}
    for item_id, src in builtin_agents(template).items():
        try:
            default = src.read_text(errors="replace")
        except OSError:
            continue
        it = have.get(item_id)
        if it is not None:
            try:
                _e, _n, md = _locate(root, "agent", item_id)
                it["is_default"] = md.read_text(errors="replace").strip() == default.strip()
            except (OSError, FileNotFoundError, ValueError):
                it["is_default"] = False
            it["builtin"] = True
            continue
        meta, _b = parse_frontmatter(default)
        out["agents"].append({"kind": "agent", "id": item_id, "name": str(meta.get("name") or item_id),
                              "description": str(meta.get("description") or ""), "enabled": False,
                              "tools": tools_list(meta.get("tools")), "path": "", "builtin": True,
                              "missing": True, "is_default": True})
    out["agents"].sort(key=lambda it: (it.get("missing", False), not it["enabled"], not it.get("builtin", False),
                                       it["id"].lower()))


def restore_builtin(root, kind: str, item_id: str, template=None) -> dict:
    """Put a built-in agent type back to CVA's default text (adding it to the workspace if it was removed;
    a disabled copy stays disabled)."""
    kind = _kind(kind)
    item_id = _check_id(item_id)
    src = builtin_agents(template).get(item_id) if kind == "agent" else None
    if src is None:
        raise ValueError(f"{item_id!r} isn't one of CVA's built-in agent types.")
    root = Path(root).expanduser().resolve()
    text = src.read_text(errors="replace")
    if _exists(root, kind, item_id):
        _enabled, _node, md = _locate(root, kind, item_id)
    else:
        _node, md = _paths(root, kind, item_id, True)
    _write(_inside(_base(root, kind), md), text)
    return read_item(root, kind, item_id)


def read_item(root, kind: str, item_id: str) -> dict:
    kind = _kind(kind)
    enabled, _node, md = _locate(root, kind, item_id)
    return {**_item(root, kind, item_id, enabled, md), "content": md.read_text(errors="replace")}


# ------------------------------------------------------------------ write

def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def _validate(content: str):
    meta, _ = parse_frontmatter(content)
    if not meta.get("name") or not meta.get("description"):
        raise ValueError("Keep the header at the top: a '---' line, name: ..., description: ..., "
                         "and a closing '---' line.")


def write_item(root, kind: str, item_id: str, content: str) -> dict:
    """Save the raw file of an existing item (the editor)."""
    kind = _kind(kind)
    _validate(content)
    enabled, _node, md = _locate(root, kind, item_id)
    _write(md, content if content.endswith("\n") else content + "\n")
    return _item(root, kind, item_id, enabled, md)


def _new_id(root, kind: str, name: str) -> str:
    item_id = slugify(name)
    if not item_id:
        raise ValueError("Give it a name.")
    _check_id(item_id)
    if _exists(root, kind, item_id):
        raise FileExistsError(f"There's already a {kind} called {item_id}.")
    return item_id


def create_agent(root, name: str, description: str, instructions: str = "", tools=None) -> dict:
    """tools: list or comma string. Empty/None -> Read, Grep, Glob; 'all' or '*' -> no tools line
    (the agent inherits every tool)."""
    item_id = _new_id(root, "agent", name)
    description = " ".join(str(description or "").split())
    if not description:
        raise ValueError("Give it a description: what the agent does and when to use it.")
    tl = tools_list(tools) or list(DEFAULT_TOOLS)
    for t in tl:
        if not _TOOL.match(t):
            raise ValueError(f"Bad tool name: {t!r}.")
    head = f"---\nname: {item_id}\ndescription: {_yaml_str(description)}\n"
    if [t.lower() for t in tl] not in (["all"], ["*"]):
        head += f"tools: {', '.join(tl)}\n"
    body = (instructions or "").strip() or f"You are the {item_id} agent. {description}"
    _node, md = _paths(root, "agent", item_id, True)
    _write(md, head + "---\n\n" + body + "\n")
    return _item(root, "agent", item_id, True, md)


def create_skill(root, name: str, description: str, instructions: str = "") -> dict:
    item_id = _new_id(root, "skill", name)
    description = " ".join(str(description or "").split())
    if not description:
        raise ValueError("Give it a description: what the skill does and when to use it.")
    body = (instructions or "").strip() or "Steps..."
    title = (name or item_id).strip().replace("\n", " ")
    _node, md = _paths(root, "skill", item_id, True)
    _write(md, f"---\nname: {item_id}\ndescription: {_yaml_str(description)}\n---\n\n# {title}\n\n{body}\n")
    return _item(root, "skill", item_id, True, md)


def _rename_in(md: Path, new_name: str):
    text = md.read_text(errors="replace")
    new = re.sub(r"(?m)^name:.*$", f"name: {new_name}", text, count=1)
    _write(md, new)


def duplicate(root, kind: str, item_id: str, new_name: str = "") -> dict:
    kind = _kind(kind)
    enabled, node, md = _locate(root, kind, item_id)
    if new_name:
        new_id = _new_id(root, kind, new_name)
    else:
        new_id, n = f"{item_id}-copy", 2
        while _exists(root, kind, new_id):
            new_id, n = f"{item_id}-copy-{n}", n + 1
        _check_id(new_id)
    new_node, new_md = _paths(root, kind, new_id, enabled)
    if kind == "agent":
        new_md.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(md, new_md)
    else:
        shutil.copytree(node, new_node, symlinks=True)
    _rename_in(new_md, new_id)
    return _item(root, kind, new_id, enabled, new_md)


def set_enabled(root, kind: str, item_id: str, enabled: bool) -> dict:
    kind = _kind(kind)
    now, node, md = _locate(root, kind, item_id)
    enabled = bool(enabled)
    if now == enabled:
        return _item(root, kind, item_id, now, md)
    new_node, new_md = _paths(root, kind, item_id, enabled)
    if new_node.exists():
        raise FileExistsError(f"Can't: {new_node.name} already exists there.")
    new_node.parent.mkdir(parents=True, exist_ok=True)
    node.rename(new_node)
    if kind == "skill":   # rename SKILL.md <-> SKILL.md.disabled inside the moved folder
        (new_node / md.name).rename(new_md)
    return _item(root, kind, item_id, enabled, new_md)


def delete(root, kind: str, item_id: str, trash=None) -> dict:
    """Move the item (agent file or whole skill folder) to the Trash."""
    kind = _kind(kind)
    enabled, node, md = _locate(root, kind, item_id)
    info = _item(root, kind, item_id, enabled, md)
    (trash or TRASH)(node)
    return info
