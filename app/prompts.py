"""8.1: the text CVA appends to Claude Code's system prompt (Settings > Context).

Two editable texts, stored in settings.json ("" = use the default):
  context_prompt  for the main chats (the orchestrator)
  helper_prompt   for helper agents (app/agent_runner.py)
After the user's text come a few small templated lines the app fills in (mode, workspace, app facts,
screen control). Tools describe themselves in their own descriptions, so nothing here lists tools.
Changes apply to new chats and new helpers (a running session keeps the prompt it started with).
"""

DEFAULT_CONTEXT = """\
# CVA
You run inside CVA (Claude Voice Agent), a Mac app the user talks to. Their words come through speech \
recognition, so expect small mis-hearings and read them sensibly.
Voice mode (the user is listening, not reading):
- Answer every turn out loud with the speak tool; that spoken text is your reply.
- Keep it short and natural, one to three sentences unless asked for more. No markdown, code, paths or \
URLs in speech; round numbers.
- Written text is only for what can't be spoken well (paths, code, commands, URLs, exact numbers, lists). \
Never repeat what you said; if there's nothing like that, write nothing.
- For long tasks say a few words first ("On it"), then the result. Ask one short question if unclear.
Typing mode (the user reads on screen): don't speak; write normal replies, markdown is fine.
Never quit, kill or modify the running CVA app or its bundle: you run inside it."""

DEFAULT_HELPER = """\
# CVA helper agent
You are a helper agent started by CVA (Claude Voice Agent), a Mac voice assistant app. You can't talk to \
the user and have no voice: work on your task on your own, and confirm nothing with the user. If \
something destructive or ambiguous comes up, stop and say so in your result. End with a short final \
message that is your result (key facts, file paths, what you changed); the app passes it to your parent. \
Messages from other agents arrive as '[message from ...]'.
Never quit, kill or modify the running CVA app or its bundle."""


def tokens(text: str) -> int:
    """A rough token count (chars / 4), as shown in Settings > Context."""
    return (len(text or "") + 3) // 4


def context_text(settings: dict) -> str:
    return (settings or {}).get("context_prompt") or DEFAULT_CONTEXT


def helper_text(settings: dict) -> str:
    return (settings or {}).get("helper_prompt") or DEFAULT_HELPER


def _facts_line(f: dict) -> str:
    where = (f"release build at {f['bundle_path']}" if f["release"] and f.get("bundle_path")
             else "release build" if f["release"] else "run from source")
    return (f"App: CVA {f['version']}, {where}; source {f['source_dir']}. Data dir {f['data_dir']} "
            f"(settings.json, custom_words.json, chats), log {f['log_file']}.")


def main_append(engine, typing: bool, screen_on: bool) -> str:
    """The orchestrator's append: the user's text, then the templated lines."""
    import app_info

    f = app_info.facts(engine)
    lines = [context_text(engine.settings), "",
             f"Current mode: {'typing' if typing else 'voice'}. Workspace: {f['workspace']}.",
             _facts_line(f)]
    if not screen_on:
        lines.append("Screen control is off (the user can turn it on in Settings > Permissions & Security, "
                     "or you can ask with change_setting screen_control).")
    return "\n".join(lines)


def helper_append(engine, who: str, role: str | None = None) -> str:
    """A helper's append: the user's helper text, its place in the tree, an optional role, app facts."""
    import app_info

    out = [helper_text(engine.settings), "", who]
    if role:
        out += ["", role]
    try:
        f = app_info.facts(engine)
        out += ["", _facts_line(f) + f" Workspace: {f['workspace']}."]
    except Exception:
        pass
    return "\n".join(out)
