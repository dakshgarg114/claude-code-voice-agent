"""Tools the app gives Claude, as an in-process SDK MCP server named "app" (tools appear to Claude
as mcp__app__<name>). Each tool calls back into the Engine."""

from claude_agent_sdk import create_sdk_mcp_server, tool

import aec
import library


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "enable", "enabled")


def build_app_server(engine):
    tools = []

    def add(t):
        tools.append(t)
        return t

    # ---------------------------------------------------------------- 10.4: Custom Words
    @add
    @tool("add_custom_word", "Add a Custom Word: a name or term speech recognition should get right (correctly "
          "spelled, e.g. 'Kubernetes', 'Daksh'). Near-misses in transcripts are corrected to it, and Whisper "
          "models listen for it. Use when the user corrects a mis-heard name or term, or asks you to add one. "
          "Only names and terms, not words that could be meant literally.", {"word": str})
    async def add_custom_word(args):
        r = engine.add_custom_word(args.get("word", ""))
        if not r["ok"]:
            return _err(r["error"])
        return _ok(f"Added '{args['word']}'." if r["added"] else f"'{args['word']}' is already a custom word.")

    @add
    @tool("list_custom_words", "List the Custom Words (names and terms speech recognition corrects towards).", {})
    async def list_custom_words(_args):
        return _ok(", ".join(engine.custom_words()) or "(none)")

    @add
    @tool("remove_custom_word", "Remove a Custom Word.", {"word": str})
    async def remove_custom_word(args):
        return _ok("Removed." if engine.remove_custom_word(args.get("word", ""))["removed"] else "No such custom word.")


    # ---------------------------------------------------------------- app control (item 19)
    # 4.1: every user-facing setting (name the model uses -> (settings key, converter)).
    # Turning full_access or phone_lan ON needs the user's confirmation in a popup.
    def _keep_days(v):
        return max(int(float(v)), 0)

    def _network(v):
        x = str(v or "").strip().lower().replace("-", " ").replace("_", " ")
        x = {"this mac": "local", "mac": "local", "localhost": "local", "local only": "local", "this mac only": "local",
             "tailscale only": "tailscale", "tailnet": "tailscale", "wifi": "lan", "wi fi": "lan", "network": "lan",
             "lan": "lan", "local network": "lan"}.get(x, x)
        if x not in ("local", "tailscale", "lan"):
            raise ValueError("phone_network must be local, tailscale or lan")
        return x

    SETTABLE = {
        "speak_replies": ("mute", lambda v: not _bool(v)),
        "mic_on_at_launch": ("auto_listen", _bool),
        "pause_to_send_seconds": ("silence", lambda v: min(max(float(v), 0.5), 2.5)),
        "live_transcription": ("live_transcript", _bool),
        "smart_end_of_turn": ("smart_turn", _bool),
        "barge_in": ("barge_in", _bool),
        "aec_mode": ("aec_mode", aec.parse_mode),    # 4.9: auto / vpio / gate
        "noise_reduction": ("noise_reduction", _bool),   # 5.3
        "fuzzy_vocabulary": ("vocab_fuzzy", _bool),       # 5.10
        "remove_filler_words": ("remove_fillers", _bool), # 10.5
        "show_in_notch": ("notch_widget", _bool),         # 10.6 (shows only on Macs with a notch)
        "record_my_voice": ("record_voice", _bool),
        "keep_recordings_days": ("keep_recordings_days", _keep_days),
        "full_access": ("full_access", _bool),
        "phone_enabled": ("phone_enabled", _bool),
        "phone_lan": ("phone_lan", _bool),
        "phone_network": ("phone_network", _network),     # 6.5: local / tailscale / lan
        "screen_control": ("screen_control", _bool),      # 6.8
        "check_for_updates_automatically": ("update_auto", _bool),   # 7.3
        "auto_approve_helpers": ("auto_approve_helpers", _bool),
        "auto_resume_after_limit": ("auto_resume_after_limit", _bool),
        "usage_warmup": ("usage_warmup", _bool),
        "max_agent_depth": ("max_agent_depth", lambda v: min(max(int(float(v)), 1), 5)),
        "max_agents": ("max_agents", lambda v: min(max(int(float(v)), 0), 20)),
        "max_running_chats": ("max_running_chats", lambda v: min(max(int(float(v)), 1), 10)),
        "unload_voice_models_after_minutes": ("unload_models_min", lambda v: min(max(int(float(v)), 0), 240)),
        "usage_reserve_percent": ("usage_reserve", lambda v: 0 if str(v).lower() in ("off", "false", "no") else
                                  min(max(int(float(str(v).rstrip("%"))), 0), 99)),   # 8.4: 0 = off
    }
    ALIASES = {"phone_access": "phone_enabled", "phone": "phone_enabled", "allow_lan": "phone_lan",
               "lan": "phone_lan", "tailscale": "phone_lan", "mute": "speak_replies",
               "phone_network_access": "phone_network", "who_can_connect": "phone_network", "network_access": "phone_network",
               "auto_approve": "auto_approve_helpers", "auto_approve_agents": "auto_approve_helpers",
               "silence": "pause_to_send_seconds", "smart_turn": "smart_end_of_turn",
               "live_transcript": "live_transcription", "auto_listen": "mic_on_at_launch",
               "record_voice": "record_my_voice", "auto_resume": "auto_resume_after_limit",
               "echo_cancellation": "aec_mode", "aec": "aec_mode",
               "warm_up": "usage_warmup", "warmup": "usage_warmup", "warm_up_usage_window": "usage_warmup",
               "unload_models_min": "unload_voice_models_after_minutes",
               "unload_voice_models_after": "unload_voice_models_after_minutes",
               "unload_models": "unload_voice_models_after_minutes",
               "model_unload_minutes": "unload_voice_models_after_minutes",
               "noise_suppression": "noise_reduction", "denoise": "noise_reduction",
               "background_noise_reduction": "noise_reduction", "vocab_fuzzy": "fuzzy_vocabulary",
               "fix_near_misses": "fuzzy_vocabulary", "fuzzy_matching": "fuzzy_vocabulary", "noise_cancellation": "noise_reduction",
               "notch_widget": "show_in_notch", "notch": "show_in_notch",
               "remove_fillers": "remove_filler_words", "filler_words": "remove_filler_words", "strip_fillers": "remove_filler_words",
               "running_chats": "max_running_chats", "chats_at_once": "max_running_chats",
               "running_chats_at_once": "max_running_chats", "max_chats": "max_running_chats"}
    CONFIRM_ON = {
        "full_access": ("Turn on full access", "Let Claude (and the helpers it starts) use every tool "
                        "without asking?"),
        "phone_lan": ("Allow LAN access", "Let the phone server listen on your whole Wi-Fi network (LAN)? "
                      "Anyone on the network with the link can control Claude on this Mac."),
        "phone_network": ("Allow LAN access", "Let the phone server listen on your whole Wi-Fi network (LAN)? "
                          "Anyone on the network with the link can control Claude on this Mac."),
    }
    CONFIRM_ON["screen_control"] = ("Turn on screen control", "Let Claude see your screen and click and type "
                                    "on this Mac? It asks before password fields and payments.")
    CONFIRM_VALUE = {"phone_network": "lan"}      # 6.5: only this value needs the popup

    def find_chat(query: str):
        q = (query or "").strip().lower()
        chats = engine.list_chats()
        for c in chats:
            if c["id"] == q:
                return c
        import difflib
        best = max(chats, key=lambda c: difflib.SequenceMatcher(None, q, c["title"].lower()).ratio()
                   + (0.5 if q and q in c["title"].lower() else 0), default=None)
        return best

    @add
    @tool("rename_chat", "Rename the current chat.", {"title": str})
    async def rename_chat(args):
        engine.rename_chat(engine.chat["id"], args["title"])
        return _ok(f"Renamed to '{args['title']}'.")

    @add
    @tool("list_chats", "List saved chats (id, title), newest first.", {})
    async def list_chats(_args):
        chats = engine.list_chats()[:30]
        return _ok("\n".join(f"{c['id']}: {c['title']}" for c in chats) or "(no chats)")

    @add
    @tool("new_chat", "Start a new, empty chat. Happens right after your current reply finishes, "
          "so say what you're doing first.", {})
    async def new_chat(_args):
        engine.defer(engine.new_chat)
        return _ok("A new chat will open when this reply finishes.")

    @add
    @tool("switch_chat", "Open another saved chat by id or (part of) its title ('switch to the X "
          "chat'). Happens right after your current reply finishes. Chats keep running in the "
          "background, so nothing is lost by switching.", {"chat": str})
    async def switch_chat(args):
        c = find_chat(args["chat"])
        if not c:
            return _err("No saved chats.")
        engine.defer(lambda: engine.open_chat(c["id"]))
        return _ok(f"Will open '{c['title']}' when this reply finishes.")

    @add
    @tool("switch_model", "Switch the Claude model of this chat ('switch to Sonnet', 'use Haiku'): "
          "model is opus, sonnet, haiku, fable or default. Takes effect from your next reply, in the same "
          "conversation (no restart).", {"model": str})
    async def switch_model(args):
        if engine.parse_model(args.get("model") or "") is None:
            return _err("Unknown model. Use opus, sonnet, haiku, fable or default.")
        r = engine.set_chat_model(args["model"])
        return _ok(f"This chat now uses {r['label']}.")

    @add
    @tool("compact_chat", "Compact this chat's conversation (like /compact): Claude Code summarises the "
          "history to free context. Optional focus: what the summary should keep. Runs right after your "
          "current reply, so say what you're doing first.",
          {"type": "object", "properties": {"focus": {"type": "string"}}})
    async def compact_chat(args):
        focus = (args.get("focus") or "").strip()
        engine.defer(lambda: engine.send_text("/compact" + (f" {focus}" if focus else "")))
        return _ok("The conversation will be compacted when this reply finishes.")

    @add
    @tool("chats_status", "What's happening in the user's other chats ('what's happening in my other "
          "chats?'): for each live chat, whether it is working, its current activity, unread replies, "
          "popups waiting for an answer, and its last reply. Summarise it in a sentence or two.", {})
    async def chats_status(_args):
        rows = [r for r in (engine.chats_overview() if hasattr(engine, "chats_overview") else [])
                if not r.get("active")]
        if not rows:
            return _ok("No other chats are open or running.")
        lines = []
        for r in rows:
            state = ("waiting for a free slot" if r.get("waiting") else "working" if r.get("busy")
                     else "failed" if r.get("failed") else "idle")
            extra = []
            if r.get("unread"):
                extra.append(f"{r['unread']} unread repl{'y' if r['unread'] == 1 else 'ies'}")
            if r.get("prompts"):
                extra.append(f"{r['prompts']} popup(s) waiting for the user")
            lines.append(f"- '{r['title']}': {state}" + (f" ({', '.join(extra)})" if extra else "")
                         + (f"; now: {r['activity']}" if r.get("activity") else "")
                         + (f"; last reply: {r['last_reply'][:160]}" if r.get("last_reply") else ""))
        return _ok("\n".join(lines))

    @add
    @tool("delete_chat", "Delete a saved chat by id or title. The user must confirm in a popup "
          "(by voice or click).", {"chat": str})
    async def delete_chat(args):
        c = find_chat(args["chat"])
        if not c:
            return _err("No such chat.")
        ok = await engine._open_prompt({"kind": "permission", "tool": "delete_chat",
                                        "label": f"Delete chat “{c['title']}”",
                                        "detail": f"Delete the chat “{c['title']}”? This can't be undone."})
        if ok is not True:
            return _ok("The user didn't confirm; nothing was deleted.")
        if c["id"] == engine.chat["id"]:
            engine.defer(lambda: engine.delete_chat(c["id"]))
            return _ok("Deleting this chat when the reply finishes.")
        engine.delete_chat(c["id"])
        engine.emit({"type": "chats", "chats": engine.list_chats()})
        return _ok(f"Deleted '{c['title']}'.")

    @add
    @tool("get_settings", "Show the app's current settings and which tools are allowed.", {})
    async def get_settings(_args):
        st = engine.settings
        lines = [f"{k}: {st.get(key) if key != 'mute' else not st.get('mute')}"
                 for k, (key, _) in SETTABLE.items()]
        lines.append(f"allowed_tools: {', '.join(st.get('allow') or []) or '(only safe read-only tools)'}")
        lines.append(f"workspace_folder: {st.get('cwd')} (change with change_workspace_folder)")
        lines.append(f"mode: {st.get('mode', 'voice')} (change with set_mode)")
        return _ok("\n".join(lines))

    @add
    @tool("change_setting", "Change an app setting. name is one of: " + ", ".join(SETTABLE) +
          ". value is the new value (true/false, a number, auto/vpio/gate for aec_mode, local/tailscale/lan for phone_network). Turning full_access on, or the phone onto the LAN, needs "
          "the user's confirmation in a popup. (Workspace folder: change_workspace_folder; voice/typing: "
          "set_mode; tool permissions: set_tool_allowed.)", {"name": str, "value": str})
    async def change_setting(args):
        name = str(args.get("name") or "").strip().lower().replace(" ", "_").replace("-", "_")
        name = ALIASES.get(name, name)
        if name not in SETTABLE:
            return _err(f"Unknown setting. Use one of: {', '.join(SETTABLE)}")
        key, conv = SETTABLE[name]
        try:
            value = conv(args.get("value"))
        except Exception:
            return _err("Bad value.")
        needs = (value == CONFIRM_VALUE[key] and engine.settings.get(key) != value) if key in CONFIRM_VALUE \
            else (value and not engine.settings.get(key))
        if key in CONFIRM_ON and needs:
            label, detail = CONFIRM_ON[key]
            ok = await engine._open_prompt({"kind": "permission", "tool": key, "label": label,
                                            "detail": detail})
            if ok is not True:
                return _ok(f"The user didn't confirm; {name} is unchanged.")
        engine.update_settings({key: value})
        engine.emit({"type": "settings", "settings": engine.settings})
        extra = ""
        if key.startswith("phone_") and getattr(engine, "phone", None) is not None:
            try:
                info = engine.phone.info()
                extra = (" The phone server is " + ("running." if info.get("running") else "off.") +
                         " The link is in Settings > Phone link (don't read it aloud).")
            except Exception:
                pass
        return _ok(f"{name} set to {value if key != 'mute' else not value}.{extra} (Takes effect from the "
                   f"next reply if it changes permissions or speech.)")

    @add
    @tool("set_tool_enabled", "Turn a tool on or off for Claude (Settings > Tools): a built-in tool "
          "(Bash, Read, Edit, Write, Grep, Glob, WebSearch, WebFetch, Task, ...) or a whole MCP server by name "
          "(e.g. 'claude.ai Gmail'). Turning one on asks the user first.", {"tool": str, "on": bool})
    async def set_tool_enabled(args):
        name = str(args.get("tool") or "").strip()
        if not name:
            return _err("Name a tool or MCP server.")
        on = args.get("on") is not False and _bool(args.get("on", True))
        if on:
            ok = await engine._open_prompt({"kind": "permission", "tool": name, "label": f"Turn on {name}",
                                            "detail": f"Let Claude use {name} again?"})
            if ok is not True:
                return _ok("The user didn't confirm; nothing changed.")
        engine.set_tool_enabled(name, on)
        return _ok(f"{name} is now {'on' if on else 'off'}. It applies from the next reply.")

    @add
    @tool("set_tool_allowed", "Allow or disallow a tool without a popup when full access is off, "
          "e.g. Edit, Write, Bash.", {"tool": str, "allowed": bool})
    async def set_tool_allowed(args):
        allow = set(engine.settings.get("allow") or [])
        name = args["tool"].strip()
        if args["allowed"]:
            ok = await engine._open_prompt({"kind": "permission", "tool": name,
                                            "label": f"Always allow {name}",
                                            "detail": f"Let Claude use {name} without asking from now on?"})
            if ok is not True:
                return _ok("The user didn't confirm.")
            allow.add(name)
        else:
            allow.discard(name)
        engine.update_settings({"allow": sorted(allow)})
        engine.emit({"type": "settings", "settings": engine.settings})
        return _ok(f"{name} {'allowed' if args['allowed'] else 'no longer allowed'}.")

    @add
    @tool("set_microphone", "Turn the microphone on or off. If you turn it off the user can only type "
          "or click the mic button to talk again, so confirm first.", {"on": bool})
    async def set_microphone(args):
        engine.defer(lambda: engine.set_listening(bool(args["on"])))
        return _ok(f"Mic will turn {'on' if args['on'] else 'off'} after this reply.")

    PANEL_ALIASES = {"library": "agents_skills", "skills": "agents_skills", "files": "agents_skills",
                     "agents_and_skills": "agents_skills", "agents_&_skills": "agents_skills"}

    @add
    @tool("open_panel", "Open a panel of the app's right sidebar: usage, remote, agents_skills (the "
          "Agents & Skills library: agent types and skills in the workspace), agents (running helper "
          "agents), schedules (reminders and scheduled tasks); or 'settings', or 'close' to hide the sidebar.", {"panel": str})
    async def open_panel(args):
        panel = args["panel"].strip().lower().replace(" ", "_").replace("-", "_")
        panel = PANEL_ALIASES.get(panel, panel)
        if panel not in ("usage", "remote", "agents_skills", "agents", "schedules", "settings", "close"):
            return _err("panel must be usage, remote, agents_skills, agents, schedules, settings or close.")
        engine.emit({"type": "ui", "action": "open_panel", "panel": panel})
        return _ok(f"Opened {panel}.")

    # ---------------------------------------------------------------- agents & skills (R5)
    def lib_changed():
        engine.emit({"type": "library"})

    @add
    @tool("list_agent_types", "List the agent types defined in the workspace (.claude/agents/): "
          "name, description, tools, and whether each is enabled.", {})
    async def list_agent_types(_args):
        items = library.list_items(engine._ws_root())["agents"]
        return _ok("\n".join(f"{a['name']}{'' if a['enabled'] else ' (disabled)'}: {a['description']}"
                             f" [tools: {', '.join(a['tools']) or 'all'}]" for a in items) or "(none)")

    @add
    @tool("list_skills", "List the skills defined in the workspace (.claude/skills/): name, "
          "description, and whether each is enabled.", {})
    async def list_skills(_args):
        items = library.list_items(engine._ws_root())["skills"]
        return _ok("\n".join(f"{s['name']}{'' if s['enabled'] else ' (disabled)'}: {s['description']}"
                             for s in items) or "(none)")

    @add
    @tool("create_agent_type", "Create a new agent type (a subagent definition in the workspace's "
          ".claude/agents/). name: short, becomes a lowercase-dashed id. description: what it does "
          "and when to use it. instructions: its system prompt, in second person. tools: comma list "
          "such as 'Read, Grep, Glob, Edit, Write, Bash, WebSearch, WebFetch' (empty = Read, Grep, "
          "Glob; 'all' = every tool). Never overwrites an existing one.",
          {"name": str, "description": str, "instructions": str, "tools": str})
    async def create_agent_type(args):
        try:
            it = library.create_agent(engine._ws_root(), args.get("name", ""), args.get("description", ""),
                                      args.get("instructions", ""), args.get("tools", ""))
        except Exception as e:
            return _err(str(e))
        lib_changed()
        return _ok(f"Created agent type '{it['id']}' ({it['path']}), tools: "
                   f"{', '.join(it['tools']) or 'all'}.")

    @add
    @tool("create_skill", "Create a new skill in the workspace (.claude/skills/<name>/SKILL.md). "
          "name: short, becomes a lowercase-dashed id. description: what it does and when to use it "
          "(this is how it gets picked). instructions: the steps, in markdown. Never overwrites an "
          "existing one.", {"name": str, "description": str, "instructions": str})
    async def create_skill(args):
        try:
            it = library.create_skill(engine._ws_root(), args.get("name", ""), args.get("description", ""),
                                      args.get("instructions", ""))
        except Exception as e:
            return _err(str(e))
        lib_changed()
        return _ok(f"Created skill '{it['id']}' ({it['path']}).")

    @add
    @tool("set_agent_or_skill_enabled", "Disable or re-enable an agent type or a skill. kind: "
          "'agent' or 'skill'. Disabled ones stay in the library but aren't loaded.",
          {"kind": str, "name": str, "enabled": bool})
    async def set_agent_or_skill_enabled(args):
        try:
            root = engine._ws_root()
            item_id = library.resolve(root, args["kind"], args["name"])
            it = library.set_enabled(root, args["kind"], item_id, _bool(args["enabled"]))
        except Exception as e:
            return _err(str(e))
        lib_changed()
        return _ok(f"{it['kind'].title()} '{it['id']}' is now {'enabled' if it['enabled'] else 'disabled'}.")

    @add
    @tool("delete_agent_or_skill", "Delete an agent type or a skill (moved to the macOS Trash). "
          "kind: 'agent' or 'skill'. The user must confirm in a popup.", {"kind": str, "name": str})
    async def delete_agent_or_skill(args):
        try:
            root = engine._ws_root()
            kind = library._kind(args["kind"])
            item_id = library.resolve(root, kind, args["name"])
        except Exception as e:
            return _err(str(e))
        ok = await engine._open_prompt({"kind": "permission", "tool": "delete_agent_or_skill",
                                        "label": f"Delete {kind} “{item_id}”",
                                        "detail": f"Move the {kind} “{item_id}” to the Trash?"})
        if ok is not True:
            return _ok("The user didn't confirm; nothing was deleted.")
        try:
            library.delete(root, kind, item_id)
        except Exception as e:
            return _err(str(e))
        lib_changed()
        return _ok(f"Moved the {kind} '{item_id}' to the Trash.")

    @add
    @tool("replay_message", "Play one of your earlier spoken replies again. which: 'last' (default), "
          "'previous', or a number counted back from the latest (1 = last).", {"which": str})
    async def replay_message(args):
        spoken = [i for i, m in enumerate(engine.chat["messages"]) if m.get("kind") == "speech"]
        w = (args.get("which") or "last").strip().lower()
        n = 1 if w in ("", "last", "latest") else 2 if w == "previous" else int(w) if w.isdigit() else 1
        # the speak call of the current reply hasn't happened yet, so count from finished replies
        if len(spoken) < n:
            return _err("No such spoken reply.")
        idx = spoken[-n]
        engine.defer(lambda: engine.replay(idx))
        return _ok("Replaying it after this reply. Don't speak again in this reply.")

    # ---------------------------------------------------------------- R8: voice / typing mode
    @add
    @tool("set_mode", "Switch the app between 'voice' mode (mic on, you answer out loud, short) and "
          "'typing' mode (mic off, no speech, full written replies with markdown). Use when the user says "
          "e.g. 'switch to typing mode' or 'back to voice mode'. Happens right after this reply, so "
          "confirm in a few words first.", {"mode": str})
    async def set_mode(args):
        mode = "typing" if str(args.get("mode", "")).strip().lower().startswith("typ") else "voice"
        if mode == engine.settings.get("mode", "voice"):
            return _ok(f"Already in {mode} mode.")
        engine.defer(lambda: engine.set_mode(mode))
        return _ok(f"Switching to {mode} mode after this reply.")

    # ---------------------------------------------------------------- R7: workspace folder
    WS_OPTIONS = [("Copy the current setup", "copy"), ("Move it", "move"),
                  ("Start fresh from the template", "fresh"), ("Cancel", "cancel")]

    @add
    @tool("change_workspace_folder", "Change the workspace folder the orchestrator (you) runs in. `path` "
          "is a full folder path (~ allowed). If the new folder has no CLAUDE.md or .claude/, the user "
          "picks in a popup (by voice or click): copy the current setup, move it, start fresh from the "
          "template, or cancel; pass `mode` (copy/move/fresh) only if the user already said which. Your "
          "session restarts in the new folder after this reply (a new chat; helper agents stop), so say "
          "that first.", {"type": "object", "properties": {
              "path": {"type": "string"}, "mode": {"type": "string", "enum": ["copy", "move", "fresh"]}},
              "required": ["path"]})
    async def change_workspace_folder(args):
        import os
        path = os.path.expanduser((args.get("path") or "").strip())
        if not os.path.isabs(path):
            return _err("Give a full folder path, like ~/Desktop/Orchestrator.")
        info = engine.workspace_choice(path)
        if info["same"]:
            return _ok("That's already the workspace folder.")
        mode = args.get("mode")
        warn = "The orchestrator session restarts in the new folder (a new chat starts there)."
        if info["needs_choice"] and mode not in ("copy", "move", "fresh"):
            labels = [l for l, m in WS_OPTIONS if info["old_has_setup"] or m in ("fresh", "cancel")]
            q = (f"{path} has no orchestrator setup yet (CLAUDE.md, .claude/). What should I do? {warn}")
            ans = await engine._open_prompt({"kind": "question", "questions": [{
                "question": q, "header": "Workspace", "multiSelect": False,
                "options": [{"label": l, "description": ""} for l in labels]}]})
            label = (ans or {}).get(q) if isinstance(ans, dict) else None
            mode = dict(WS_OPTIONS).get(label)
            if mode in (None, "cancel"):
                return _ok("The user cancelled; the workspace folder is unchanged.")
        elif not info["needs_choice"]:
            ok = await engine._open_prompt({"kind": "permission", "tool": "change_workspace",
                                            "label": "Change the workspace folder",
                                            "detail": f"Switch the orchestrator to {path}? {warn}"})
            if ok is not True:
                return _ok("The user didn't confirm; the workspace folder is unchanged.")
        engine.defer(lambda: engine.change_workspace(path, mode))
        return _ok(f"Switching the workspace to {path} ({mode or 'existing setup'}) when this reply "
                   f"finishes. {warn}")

    # ---------------------------------------------------------------- 4.7: schedules and reminders
    WHEN_PROPS = {
        "at": {"type": "string", "description": "One-shot time as ISO 8601 LOCAL time, e.g. 2026-11-29T17:00. "
               "Resolve natural phrases yourself ('at 5' = the next 17:00, 'tomorrow morning' = tomorrow 09:00)."},
        "in_minutes": {"type": "number", "description": "One-shot, relative: run this many minutes from now."},
        "cron": {"type": "string", "description": "Recurring: a 5-field cron expression in local time "
                 "(minute hour day-of-month month day-of-week), e.g. '0 9 * * 1-5' = every weekday at 9."},
    }

    def sched_changed():
        fn = getattr(engine, "schedules_changed", None)
        if fn:
            fn()

    def now_line():
        import time as _t
        return _t.strftime("Current local time: %A %Y-%m-%d %H:%M %Z.")

    @add
    @tool("schedule_reminder", "Set a reminder: at the time, the app shows it in the chat and says it out loud "
          "(in voice mode). Give exactly one of at / in_minutes / cron. " + "Runs only while the app is open; "
          "missed ones are shown at the next launch.",
          {"type": "object", "properties": {"text": {"type": "string", "description": "What to remind the user of."},
                                            **WHEN_PROPS}, "required": ["text"]})
    async def schedule_reminder(args):
        try:
            it = engine.schedules.add("reminder", args.get("text"), at=args.get("at"), cron=args.get("cron"),
                                      in_minutes=args.get("in_minutes"))
        except Exception as e:
            return _err(f"{e} {now_line()}")
        sched_changed()
        return _ok(f"Reminder set: {engine.schedules.line(it)}. {now_line()} Confirm the time to the user in words.")

    @add
    @tool("schedule_task", "Schedule a task: at the time, the app starts a helper agent with this task (the "
          "user approves it in a popup unless auto-approve is on). Its result reaches you silently unless "
          "notify=true. Give exactly one of at / in_minutes / cron. Runs only while the app is open; missed "
          "ones are offered at the next launch.",
          {"type": "object", "properties": {
              "task": {"type": "string", "description": "The full, standalone task for the helper."},
              "name": {"type": "string", "description": "Short name for the helper, e.g. 'inbox-check'."},
              "agent_type": {"type": "string", "description": "Optional agent type from .claude/agents/."},
              "notify": {"type": "boolean", "description": "True if the user wants to hear the result."},
              **WHEN_PROPS}, "required": ["task"]})
    async def schedule_task(args):
        try:
            it = engine.schedules.add("task", args.get("task"), at=args.get("at"), cron=args.get("cron"),
                                      in_minutes=args.get("in_minutes"), agent_type=args.get("agent_type"),
                                      notify=_bool(args.get("notify", False)), name=args.get("name"))
        except Exception as e:
            return _err(f"{e} {now_line()}")
        sched_changed()
        return _ok(f"Task scheduled: {engine.schedules.line(it)}. {now_line()} Confirm the time to the user in words.")

    @add
    @tool("list_schedules", "List the scheduled reminders and tasks (id, kind, text, when, next run, paused).", {})
    async def list_schedules(_args):
        items = [i for i in engine.schedules.items]
        body = "\n".join(engine.schedules.line(i) for i in items) or "(no schedules)"
        return _ok(f"{body}\n{now_line()}")

    @add
    @tool("cancel_schedule", "Delete a scheduled reminder or task by id (e.g. s3) or part of its text.",
          {"schedule": str})
    async def cancel_schedule(args):
        try:
            it = engine.schedules.remove(args.get("schedule") or "")
        except Exception as e:
            return _err(str(e))
        sched_changed()
        return _ok(f"Cancelled {it['id']}: {it['text'][:80]!r}.")

    @add
    @tool("pause_schedule", "Pause (paused=true) or resume (paused=false) a scheduled reminder or task by id or "
          "part of its text.", {"type": "object", "properties": {"schedule": {"type": "string"},
                                                                 "paused": {"type": "boolean"}},
                                "required": ["schedule"]})
    async def pause_schedule(args):
        try:
            it = engine.schedules.set_paused(args.get("schedule") or "", args.get("paused", True) is not False
                                             and _bool(args.get("paused", True)))
        except Exception as e:
            return _err(str(e))
        sched_changed()
        return _ok(f"{it['id']} is now {'paused' if it['paused'] else 'active'}: {engine.schedules.line(it)}.")

    @add
    @tool("check_for_updates", "Check GitHub for a newer CVA release ('check for updates'). Says the current and "
          "latest version and what's new.", {})
    async def check_for_updates(_args):
        import asyncio
        st = await asyncio.get_running_loop().run_in_executor(None, engine.update_check)
        if st.get("error"):
            return _ok(f"Couldn't check: {st['error']} (CVA {st['current']}).")
        if not st.get("available"):
            return _ok(f"CVA {st['current']} is up to date" + (f" (latest release {st['latest']})." if st.get("latest") else "."))
        msg = f"CVA {st['latest']} is available (this is {st['current']})."
        if st.get("dev_note"):
            msg += " " + st["dev_note"]
        else:
            msg += " Use update_app to install it (it asks the user first)."
        return _ok(msg + "\nWhat's new:\n" + (st.get("notes") or "")[:1500])

    @add
    @tool("update_app", "Update CVA to the latest release ('update CVA'): downloads it, checks it, and restarts the "
          "app. The user must confirm in a popup first. Running chats are saved and helpers keep running.", {})
    async def update_app(_args):
        st = engine.update_status()
        if st.get("dev_note"):
            return _ok(st["dev_note"])
        if not st.get("latest"):
            import asyncio
            st = await asyncio.get_running_loop().run_in_executor(None, engine.update_check)
        if not st.get("available"):
            return _ok(f"CVA {st['current']} is already up to date.")
        ok = await engine._open_prompt({"kind": "permission", "tool": "update_app",
                                        "label": f"Update CVA to {st['latest']}",
                                        "detail": f"Update CVA from {st['current']} to {st['latest']}? It downloads "
                                                  "the release, checks it, then quits and opens again."})
        if ok is not True:
            return _ok("The user didn't confirm; CVA was not updated.")
        engine.defer(engine.update_start)   # after this reply has been spoken
        return _ok(f"Updating to {st['latest']} after this reply: tell the user CVA will download it and restart "
                   "by itself (progress shows at the top of the window).")

    for extra in getattr(engine, "extra_app_tools", lambda: [])():
        tools.append(extra)
    if (getattr(engine, "settings", None) or {}).get("screen_control"):     # 6.8
        tools.extend(screen_tools(engine))

    return create_sdk_mcp_server("app", tools=tools), {f"mcp__app__{t.name}" for t in tools}


# ---------------------------------------------------------------- 6.8 screen control


def screen_tools(engine):
    """The orchestrator's screen tools (only while Settings > Screen control is on). Every action is a
    tool call, so it shows in the chat as a tool card; risky ones ask the user with a popup first."""
    import asyncio
    import screen as scr

    def ctl():
        sc = getattr(engine, "screen", None)
        if sc is None:
            sc = engine.screen = scr.ScreenControl()
        return sc

    async def run(fn, *a):
        return await asyncio.to_thread(fn, *a)

    def alert(text):
        try:
            engine.emit({"type": "toast", "title": "Screen control", "text": text, "failed": True})
        except Exception:
            pass

    async def ask(label, detail):
        ok = await engine._open_prompt({"kind": "permission", "tool": "screen_control", "label": label, "detail": detail})
        return ok is True

    @tool("screenshot", "See the Mac's screen. display: 0 = main (default), 1.. = others; or window_id (from "
          "list_windows) or app (an app name) for one window. Returns an image; click/move/scroll then take "
          "coordinates in this image's pixels. Take a fresh one before clicking and another to check the result. "
          "'Check my screen': take one and say in a sentence or two what matters (a dialog, an error). If a "
          "helper seems stuck on a dialog (permission, trust, confirm), say what it is and approve it only if "
          "it's clearly the helper's own task; otherwise ask the user.", {"type": "object", "properties": {
              "display": {"type": "integer"}, "window_id": {"type": "integer"}, "app": {"type": "string"}}})
    async def screenshot(args):
        try:
            r = await run(ctl().screenshot, args.get("display"), args.get("window_id"), args.get("app"))
        except Exception as e:
            return _err(str(e))
        return {"content": [{"type": "image", "data": r["data"], "mimeType": r["mime"]}, {"type": "text", "text": r["text"]}]}

    @tool("list_windows", "List the windows on screen (front to back): id, app, title, position and size in points.", {})
    async def list_windows(_args):
        try:
            wins = await run(ctl().list_windows)
        except Exception as e:
            return _err(str(e))
        lines = [f"{w['id']}: {w['app']} — {w['title'] or 'untitled'} at {w['bounds'][0]:.0f},{w['bounds'][1]:.0f} "
                 f"size {w['bounds'][2]:.0f}x{w['bounds'][3]:.0f}{' (overlay)' if w.get('layer') else ''}" for w in wins[:40]]
        return _ok("\n".join(lines) or "No windows on screen.")

    @tool("focus_app", "Bring a running app to the front.", {"name": str})
    async def focus_app(args):
        try:
            await run(ctl().focus_app, args["name"])
        except Exception as e:
            return _err(str(e))
        return _ok(f"{args['name']} is in front. Take a screenshot to see it.")

    @tool("click", "Click at x, y in the last screenshot's pixels. button: left (default) or right; double: true "
          "for a double-click. Password fields and payment buttons ask the user first; macOS security prompts "
          "can't be clicked (tell the user).", {"type": "object", "properties": {
              "x": {"type": "number"}, "y": {"type": "number"}, "button": {"type": "string"}, "double": {"type": "boolean"}},
              "required": ["x", "y"]})
    async def click(args):
        sc = ctl()
        try:
            gx, gy = sc.to_global(float(args["x"]), float(args["y"]))
            chk = await run(sc.check_click, gx, gy)
        except Exception as e:
            return _err(str(e))
        if chk["risk"] == "secure_prompt":
            alert("A macOS security prompt needs your click: " + chk["reason"])
            return _err(chk["reason"] + " Ask the user to click it; it has been told with an alert.")
        if chk["risk"] in ("password", "payment"):
            if not await ask("Click " + chk["reason"] + "?", "Claude wants to click " + chk["reason"] + " on your screen."):
                return _ok("The user said no: not clicked.")
        try:
            r = await run(sc.click, args["x"], args["y"], args.get("button") or "left", bool(args.get("double")))
        except Exception as e:
            return _err(str(e))
        if r["note"]:
            alert("A dialog may need your click (it ignored Claude's).")
        return _ok(f"Clicked at screen point ({r['x']:.0f}, {r['y']:.0f}).{r['note']}")

    @tool("move", "Move the pointer to x, y (last screenshot's pixels), e.g. to show a tooltip.",
          {"x": float, "y": float})
    async def move(args):
        try:
            r = await run(ctl().move, args["x"], args["y"])
        except Exception as e:
            return _err(str(e))
        return _ok(f"Pointer at ({r['x']:.0f}, {r['y']:.0f}).")

    @tool("scroll", "Scroll at x, y (last screenshot's pixels): dy lines (negative = down), dx sideways.",
          {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                            "dy": {"type": "integer"}, "dx": {"type": "integer"}}, "required": ["x", "y", "dy"]})
    async def scroll(args):
        try:
            await run(ctl().scroll, args["x"], args["y"], args["dy"], args.get("dx") or 0)
        except Exception as e:
            return _err(str(e))
        return _ok("Scrolled.")

    @tool("type_text", "Type text into whatever has keyboard focus. Never passwords: a password field asks the user.",
          {"text": str})
    async def type_text(args):
        sc = ctl()
        text = str(args.get("text") or "")
        chk = await run(sc.check_typing, text)
        if chk["risk"]:
            if not await ask("Type into " + ("a password field" if chk["risk"] == "password" else "this field") + "?",
                             f"Claude wants to type {len(text)} characters: {chk['reason']}."):
                return _ok("The user said no: nothing typed.")
        try:
            r = await run(sc.type_text, text)
        except Exception as e:
            return _err(str(e))
        return _ok(f"Typed {r['chars']} characters.")

    @tool("press_keys", "Press a key or shortcut, e.g. \"return\", \"escape\", \"cmd+s\", \"cmd+shift+t\", \"tab\".",
          {"keys": str})
    async def press_keys(args):
        try:
            r = await run(ctl().press_keys, args["keys"])
        except Exception as e:
            return _err(str(e))
        return _ok(f"Pressed {r['keys']}.")

    return [screenshot, list_windows, focus_app, click, move, scroll, type_text, press_keys]
