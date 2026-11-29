"""One-line labels and details for tool calls (shared by the engine, the agent hub and the detached
agent runner, which must not import the engine)."""

import json
from pathlib import Path


def tool_detail(name: str, inp: dict) -> str:
    """The full thing a permission popup should show (command, path, url...)."""
    inp = inp or {}
    for key in ("command", "file_path", "url", "path", "pattern", "query", "prompt", "description"):
        if inp.get(key):
            return str(inp[key])[:600]
    try:
        return json.dumps(inp)[:600]
    except Exception:
        return ""


def tool_label(name: str, inp: dict) -> str:
    inp = inp or {}

    def short(p):
        return Path(str(p)).name or str(p)

    if name.startswith(("mcp__hub__", "mcp__app__")):
        sub = name.split("__", 2)[2]
        if sub == "spawn_agent":
            return f"Asked for a helper '{inp.get('name', '')}'"
        if sub == "message_agent":
            return f"Messaged {inp.get('to', '')}"
        return sub.replace("_", " ").capitalize()
    if name == "Read":
        return f"Read {short(inp.get('file_path', ''))}"
    if name in ("Glob", "Grep"):
        return f"Searched for {inp.get('pattern', '')}"
    if name == "Bash":
        return f"Ran {str(inp.get('command', ''))[:60]}"
    if name in ("Edit", "Write"):
        return f"{'Edited' if name == 'Edit' else 'Wrote'} {short(inp.get('file_path', ''))}"
    if name == "WebSearch":
        return f"Searched the web for {inp.get('query', '')}"
    if name == "WebFetch":
        return f"Opened {inp.get('url', '')}"
    if name == "TodoWrite":
        return "Updated the task list"
    if name in ("Task", "Agent"):
        return f"Started sub-agent: {inp.get('description') or inp.get('subagent_type') or 'task'}"
    return name
