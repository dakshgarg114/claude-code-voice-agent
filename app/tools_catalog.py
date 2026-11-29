"""5.9: the tools the agent can use, as listed in Settings > Tools, and the explicit tool set the app
gives every Claude Code session.

Why an explicit set: Claude Code (2.1.3xx) no longer includes Grep, Glob and WebFetch in its default
tool set ("No such tool available: Grep" in a CVA session), although they still exist and work when
asked for with --tools. So the app passes `tools=[...]` (this list minus what the user turned off),
which makes the tools the agent really has match what Settings shows. Names Claude Code doesn't know
are ignored by it. AskUserQuestion and WebFetch need the permission callback, which the app always sets.
"""

from __future__ import annotations

# (name, label, what it does). Order = the order in Settings.
BUILTIN = [
    ("Bash", "Terminal", "Run shell commands"),
    ("BashOutput", "Terminal output", "Read the output of a background command"),
    ("KillShell", "Stop a command", "Stop a background command"),
    ("Read", "Read files", "Read files, images and PDFs"),
    ("Edit", "Edit files", "Change existing files"),
    ("MultiEdit", "Edit files (several changes)", "Several edits to one file at once"),
    ("Write", "Write files", "Create or overwrite files"),
    ("NotebookEdit", "Edit notebooks", "Change Jupyter notebook cells"),
    ("Grep", "Search in files", "Search file contents (ripgrep)"),
    ("Glob", "Find files", "Find files by name pattern"),
    ("WebSearch", "Web search", "Search the web"),
    ("WebFetch", "Web fetch", "Open and read a web page"),
    ("Task", "Sub-agents (Agent)", "Claude Code's own sub-agents inside a session"),
    ("Agent", "Sub-agents (Agent)", None),          # newer name of Task; shown as one row with Task
    ("TodoWrite", "Task list", "Keep a to-do list while working"),
    ("AskUserQuestion", "Ask you questions", "Multiple-choice questions you answer by voice or click"),
    ("Skill", "Skills", "Use the workspace's skills (.claude/skills)"),
    ("EnterPlanMode", "Plan mode", "Plan before acting"),
    ("ExitPlanMode", "Plan mode (present plan)", None),
    ("Monitor", "Monitor", "Watch a long-running command"),
    ("TaskStop", "Stop a task", "Stop a background task"),
    ("ListMcpResourcesTool", "MCP resources", "List and read resources from MCP servers"),
    ("ReadMcpResourceTool", "MCP resources (read)", None),
]
# rows that switch together with another one
TIED = {"Agent": "Task", "ExitPlanMode": "EnterPlanMode", "ReadMcpResourceTool": "ListMcpResourcesTool",
        "MultiEdit": "Edit", "BashOutput": "Bash", "KillShell": "Bash"}


def all_names() -> list[str]:
    return [n for n, _, _ in BUILTIN]


def _off(disabled) -> set:
    off = set(disabled or [])
    for tied, head in TIED.items():
        if head in off:
            off.add(tied)
    return off


def enabled(disabled=None, base: list[str] | None = None) -> list[str]:
    """The tool names to pass to Claude Code: everything (or `base`, an agent type's list) minus what's off."""
    off = _off(disabled)
    names = list(base) if base else all_names()
    if base and "Grep" not in names and "Glob" in names:      # agent types written for older Claude Code
        names.append("Grep")
    return [n for n in names if n not in off]


def is_disabled(name: str, disabled=None) -> bool:
    return name in _off(disabled)


def overview(settings: dict, safe_tools) -> list[dict]:
    """Rows for Settings > Tools: name, label, description, on/off, and the permission it runs with."""
    off = _off(settings.get("disabled_tools"))
    allow = set(settings.get("allow") or [])
    full = bool(settings.get("full_access"))
    rows = []
    for name, label, desc in BUILTIN:
        if desc is None:            # shown together with the row it is tied to
            continue
        if name in safe_tools or name in ("AskUserQuestion", "TodoWrite", "EnterPlanMode", "Skill", "TaskStop",
                                          "ListMcpResourcesTool"):
            perm = "always"         # read-only or harmless: never asks
        elif full:
            perm = "full"
        else:
            perm = "allowed" if name in allow else "ask"
        rows.append({"name": name, "label": label, "description": desc, "enabled": name not in off,
                     "permission": perm, "configurable": perm in ("ask", "allowed")})
    return rows
