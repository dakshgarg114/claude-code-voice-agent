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


# ---------------------------------------------------------------- 5.7: readable tool activity

APP_TOOL_LABELS = {
    "rename_chat": "Rename chat", "list_chats": "List chats", "new_chat": "New chat", "switch_chat": "Switch chat",
    "delete_chat": "Delete chat", "chats_status": "Check the other chats", "change_setting": "Change a setting",
    "get_settings": "Read the settings", "set_tool_allowed": "Change tool permissions", "set_mode": "Switch voice/typing",
    "set_listening": "Microphone on/off", "open_panel": "Open a panel", "replay_message": "Replay a message",
    "add_vocabulary": "Add a vocabulary fix", "list_vocabulary": "Read the vocabulary",
    "remove_vocabulary": "Remove a vocabulary fix", "spawn_agent": "Start helper", "message_agent": "Message",
    "list_agents": "List helpers", "get_agent_result": "Get a helper's result", "stop_agent": "Stop helper",
    "notify_when_done": "Tell you when a helper is done", "schedule_reminder": "Reminder",
    "schedule_task": "Schedule a task", "list_schedules": "List reminders and tasks",
    "cancel_schedule": "Cancel a schedule", "pause_schedule": "Pause a schedule",
    "switch_model": "Switch model", "compact_chat": "Compact this chat",
    "change_workspace_folder": "Change the workspace folder", "app_info": "Read app info",
    # 6.8 screen control
    "screenshot": "Look at the screen", "list_windows": "List windows", "focus_app": "Bring an app forward",
    "click": "Click", "move": "Move the pointer", "scroll": "Scroll", "type_text": "Type", "press_keys": "Press keys",
}
# (category, singular, plural) for grouping consecutive calls: "Ran 3 commands"
GROUPS = {"command": ("Ran", "command", "commands"), "read": ("Read", "file", "files"),
          "edit": ("Edited", "file", "files"), "search": ("Searched", "time", "times"),
          "web": ("Looked up", "web page", "web pages"), "agent": ("Started", "sub-agent", "sub-agents"),
          "app": ("Used", "app tool", "app tools"), "mcp": ("Used", "tool", "tools"),
          "tool": ("Used", "tool", "tools")}


def _words(s: str) -> str:
    s = str(s or "").replace("__", " ").replace("_", " ").replace("-", " ").strip()
    return s[:1].upper() + s[1:]


def _host(url: str) -> str:
    from urllib.parse import urlparse
    try:
        return urlparse(str(url)).netloc or str(url)
    except Exception:
        return str(url)


def describe(name: str, inp: dict) -> dict:
    """A friendly label, an icon key and a group for a tool call shown in the chat (5.7)."""
    inp = inp or {}

    def short(p):
        return Path(str(p)).name or str(p)

    def d(label, icon, group, **kw):
        return {"label": label, "icon": icon, "group": group, **kw}
    if name == "Bash":
        what = inp.get("description") or str(inp.get("command", ""))[:80]
        return d(f"Terminal: {what}", "term", "command")
    if name == "BashOutput":
        return d("Terminal: check a background command", "term", "command")
    if name == "KillShell" or name == "KillBash":
        return d("Terminal: stop a background command", "term", "command")
    if name == "Read":
        return d(f"Read file {short(inp.get('file_path', ''))}", "file", "read")
    if name in ("Edit", "MultiEdit"):
        return d(f"Edit file {short(inp.get('file_path', ''))}", "edit", "edit")
    if name == "Write":
        return d(f"Write file {short(inp.get('file_path', ''))}", "edit", "edit")
    if name == "NotebookEdit":
        return d(f"Edit notebook {short(inp.get('notebook_path', ''))}", "edit", "edit")
    if name == "Grep":
        return d(f"Search files for “{str(inp.get('pattern', ''))[:60]}”", "search", "search")
    if name == "Glob":
        return d(f"Find files {str(inp.get('pattern', ''))[:60]}", "search", "search")
    if name == "WebSearch":
        return d(f"Web search: {str(inp.get('query', ''))[:80]}", "globe", "web")
    if name == "WebFetch":
        return d(f"Open web page {_host(inp.get('url', ''))}", "globe", "web")
    if name == "TodoWrite":
        return d("Update the task list", "list", "tool")
    if name in ("Task", "Agent"):
        return d(f"Start sub-agent: {inp.get('description') or inp.get('subagent_type') or 'task'}", "agent", "agent")
    if name == "AskUserQuestion":
        return d("Ask you a question", "chat", "tool")
    if name == "Skill":
        return d(f"Use skill {inp.get('skill') or inp.get('name') or ''}".strip(), "tool", "tool")
    if name == "ExitPlanMode":
        return d("Present a plan", "list", "tool")
    if name.startswith("mcp__kokoro-tts__"):
        return d("Speak" if name.endswith("speak") else "Stop speaking", "speaker", "speak", hidden=True)
    if name.startswith(("mcp__app__", "mcp__hub__")):
        sub = name.split("__", 2)[2]
        base = APP_TOOL_LABELS.get(sub, _words(sub))
        extra = ""
        if sub == "spawn_agent":
            extra = f" '{inp.get('name', '')}'" + (f" ({inp['model']})" if inp.get("model") else "")
        elif sub in ("message_agent",):
            extra = f" {inp.get('to', '')}"
        elif sub in ("stop_agent", "get_agent_result"):
            extra = f" {inp.get('id', '')}"
        elif sub == "rename_chat":
            extra = f": {inp.get('title', '')}"
        elif sub == "switch_chat":
            extra = f": {inp.get('chat', '')}"
        elif sub == "change_setting":
            extra = f": {_words(inp.get('name', ''))} → {inp.get('value', '')}"
        elif sub == "schedule_reminder":
            extra = f": {str(inp.get('text', ''))[:60]}"
        elif sub == "switch_model":
            extra = f": {inp.get('model', '')}"
        elif sub == "screenshot":      # 6.8: readable screen actions
            extra = (f" (window {inp['window_id']})" if inp.get("window_id") is not None else f" ({inp['app']})" if inp.get("app")
                     else f" (display {inp['display']})" if inp.get("display") else "")
        elif sub == "click":
            extra = f"{' twice' if inp.get('double') else ''}{' (right)' if str(inp.get('button', '')).startswith('r') else ''} at {inp.get('x')}, {inp.get('y')}"
        elif sub in ("move", "scroll"):
            extra = f" at {inp.get('x')}, {inp.get('y')}"
        elif sub == "type_text":
            extra = f" {len(str(inp.get('text', '')))} characters"
        elif sub == "press_keys":
            extra = f" {inp.get('keys', '')}"
        elif sub == "focus_app":
            extra = f": {inp.get('name', '')}"
        icon = "agent" if "agent" in sub else "clock" if "schedule" in sub or "reminder" in sub else "app"
        if sub in ("screenshot", "list_windows", "focus_app", "click", "move", "scroll", "type_text", "press_keys"):
            icon = "screen"
        return d(base + extra, icon, "app", server="CVA", tool=base)
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        server = parts[1] if len(parts) > 1 else "mcp"
        tool = parts[2] if len(parts) > 2 else ""
        server = server.replace("claude_ai_", "").replace("plugin_", "")
        return d(f"{_words(server)} › {_words(tool).lower()}", "plug", "mcp", server=_words(server), tool=_words(tool))
    return d(name, "tool", "tool")


def compact_json(obj, limit: int = 1500) -> str:
    try:
        s = json.dumps(obj, indent=1, ensure_ascii=False)
    except Exception:
        s = str(obj)
    return s if len(s) <= limit else s[:limit] + "\n…"


def result_text(content, limit: int = 2000) -> str:
    """A tool result's content (str or list of blocks) as text."""
    if content is None:
        return ""
    if isinstance(content, str):
        s = content
    elif isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict):
                out.append(str(b.get("text") or ("[image]" if b.get("type") == "image" else "")))
            else:
                out.append(str(getattr(b, "text", b)))
        s = "\n".join(x for x in out if x)
    else:
        s = str(content)
    return s if len(s) <= limit else s[:limit] + "\n…"


REFUSAL_MARKERS = ("not allowed", "permission", "denied", "doesn't want to proceed", "user said no",
                   "refused", "did not approve", "nobody answered")


def is_refusal(text: str) -> bool:
    t = (text or "").lower()
    return any(m in t for m in REFUSAL_MARKERS)
