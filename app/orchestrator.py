"""Items 9 + 11: multi-agent orchestration.

The voice agent (the Engine's main session) is the root of a tree of helper agents. Every helper is
its own Claude Code session (ClaudeSDKClient) with its own reader over receive_messages(). The app is
the message hub: agents talk to their parent, children and siblings through hub tools, and every new
agent needs the user's approval first (a popup answered by click or voice).

Tools (same set for every agent, bound to the calling agent):
  root (orchestrator):  mcp__app__spawn_agent, mcp__app__message_agent, mcp__app__list_agents,
                        mcp__app__get_agent_result, mcp__app__stop_agent   (via engine.extra_app_tools)
  helpers:              mcp__hub__spawn_agent ... (an in-process SDK MCP server "hub" per helper)

When a helper finishes (a turn ends and it has no active children) its result goes to its parent
automatically. For the root (R1) that is engine.send_background(...): a silent background turn the
orchestrator receives as context (nothing shown, nothing spoken), queued until it is idle. Only when
the spawn asked for notify_when_done=true is it a turn the orchestrator answers out loud.
"""

import asyncio
import re
import threading
import time
import traceback
from types import SimpleNamespace

ROOT = "root"
ROOT_NAME = "orchestrator"
USER = "user"            # R4: the user, writing to an agent directly from its agent view
USER_TAG = "[Message from the user directly, not from the orchestrator]"
ACTIVE = ("waiting_approval", "running", "idle")
MAX_LOG = 400
RESULT_CHARS = 4000


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on")


def _detail(name: str, inp: dict) -> str:
    try:
        from engine import _tool_detail
        return _tool_detail(name, inp or {})
    except Exception:
        return ""


def _label(name: str, inp: dict) -> str:
    if name.startswith(("mcp__hub__", "mcp__app__")):
        short = name.split("__", 2)[2]
        if short == "spawn_agent":
            return f"Asked for a helper '{inp.get('name', '')}'"
        if short == "message_agent":
            return f"Messaged {inp.get('to', '')}"
        return short.replace("_", " ").capitalize()
    try:
        from engine import _tool_label
        return _tool_label(name, inp or {})
    except Exception:
        return name


def _parse_agent_file(text: str) -> tuple[dict, str]:
    """(frontmatter dict, body) of a .claude/agents/<name>.md file (simple `key: value` lines)."""
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                k, sep, v = line.partition(":")
                if sep and k.strip():
                    meta[k.strip().lower()] = v.strip().strip('"\'')
            body = text[end + 4:].lstrip("\n")
    return meta, body


def load_agent_type(cwd, name: str) -> dict | None:
    """An agent type from <cwd>/.claude/agents/ (or ~/.claude/agents/): name, description, tools, prompt."""
    from pathlib import Path

    slug = (name or "").strip()
    if not slug or "/" in slug or slug.startswith("."):
        return None
    for base in (Path(cwd).expanduser() / ".claude" / "agents", Path.home() / ".claude" / "agents"):
        f = base / f"{slug}.md"
        if f.is_file():
            meta, body = _parse_agent_file(f.read_text())
            tools = [t.strip() for t in (meta.get("tools") or "").split(",") if t.strip()]
            return {"name": meta.get("name") or slug, "description": meta.get("description", ""),
                    "tools": tools, "prompt": body.strip(), "model": meta.get("model")}
    return None


class Agent:
    def __init__(self, aid, name, parent, depth, task, why, agent_type=None, notify=False):
        self.id, self.name, self.parent, self.depth = aid, name, parent, depth
        self.task, self.why = task, why
        self.agent_type = agent_type      # R5: a .claude/agents/ type, or None for a general helper
        self.notify = bool(notify)        # R1: the user asked to be told when it's done
        self.status = "waiting_approval"
        self.activity = "Waiting for your approval"
        self.result = None
        self.last_text = ""
        self.messages: list[dict] = []
        self.created = time.time()
        self.ended = None
        self.client = None
        self.reader = None
        self.session_id = None
        self.lock = asyncio.Lock()
        self.reported = False
        self.turn_from = None
        self.cost = 0.0

    def log(self, kind: str, text: str, **extra):
        self.messages.append({"t": time.time(), "kind": kind, "text": str(text)[:2000], **extra})
        del self.messages[:-MAX_LOG]

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "parent": self.parent, "depth": self.depth,
                "agent_type": self.agent_type, "notify": self.notify, "status": self.status, "activity": self.activity, "task": self.task, "why": self.why,
                "result": self.result, "messages": self.messages[-20:], "created": self.created,
                "ended": self.ended, "cost": round(self.cost, 4)}

    def detail(self, name_of) -> dict:
        """R4: everything the agent view shows (the full transcript)."""
        return {**self.public(), "messages": list(self.messages), "parent_name": name_of(self.parent)}


class AgentHub:
    def __init__(self, engine):
        self.engine = engine
        self.agents: dict[str, Agent] = {}
        self.counter = 0

    # ------------------------------------------------------------ public

    def tree(self) -> list[dict]:
        return [a.public() for a in sorted(self.agents.values(), key=lambda a: a.created)]

    def root_tools(self):
        return self._make_tools(ROOT)

    def spawn_from_ui(self, agent_type: str, task: str, name: str | None = None) -> dict:
        """R5: the user pressed "Start agent" on an agent type. No approval popup (the user asked);
        the result reaches the orchestrator silently, like any other helper."""
        if not (task or "").strip():
            return {"ok": False, "error": "Give the agent a task."}
        if agent_type and not load_agent_type(self.engine.chat["cwd"], agent_type):
            return {"ok": False, "error": f"No agent type {agent_type!r} in this workspace."}
        coro = self._spawn(ROOT, name or agent_type or "helper", task, "Started by the user",
                           agent_type=agent_type or None, approved=True)
        if threading.current_thread() is getattr(self.engine, "loop_thread", None):
            asyncio.ensure_future(coro, loop=self.engine.loop)    # never block the engine's own loop
            return {"ok": True, "id": None}
        fut = asyncio.run_coroutine_threadsafe(coro, self.engine.loop)
        try:
            r = fut.result(timeout=20)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        text = r["content"][0]["text"]
        if r.get("is_error"):
            return {"ok": False, "error": text}
        m = re.search(r"helper (a\d+) ", text)
        return {"ok": True, "id": m.group(1) if m else None, "message": text}

    def detail(self, agent_id: str) -> dict | None:
        a = self.agents.get(agent_id)
        return a.detail(self._name_of) if a else None

    def message_from_user(self, agent_id: str, text: str) -> dict:
        """R4: the user writes (or speaks, while the agent view is open) directly to an agent. Works for
        finished agents too: their session is resumed. Nothing goes into the main chat."""
        text = (text or "").strip()
        a = self.agents.get(agent_id)
        if not a:
            return {"ok": False, "error": "No such agent."}
        if not text:
            return {"ok": False, "error": "Empty message."}
        fut = asyncio.run_coroutine_threadsafe(self._deliver(a, f"{USER_TAG} {text}", USER, shown=text),
                                               self.engine.loop)
        try:
            err = fut.result(timeout=60)
        except Exception as e:
            err = str(e)
        return {"ok": not err, **({"error": err} if err else {})}

    def stop_from_ui(self, agent_id: str) -> bool:
        if agent_id not in self.agents:
            return False
        asyncio.run_coroutine_threadsafe(self._stop(agent_id, by="the user"), self.engine.loop)
        return True

    async def stop_all(self):
        """Engine shutdown / chat switch: close every helper session and clear the tree."""
        agents = list(self.agents.values())
        self.agents.clear()
        for a in agents:
            a.status = "stopped"
        await asyncio.gather(*(self._close(a) for a in agents), return_exceptions=True)
        self._emit()

    # ------------------------------------------------------------ helpers

    def _emit(self):
        try:
            self.engine.emit({"type": "agents", "tree": self.tree()})
        except Exception:
            traceback.print_exc()

    def _name_of(self, aid) -> str:
        if aid == USER:
            return "the user"
        return ROOT_NAME if aid in (ROOT, None) else (self.agents[aid].name if aid in self.agents else aid)

    def _depth_of(self, aid) -> int:
        return 0 if aid == ROOT else self.agents[aid].depth

    def _children(self, aid):
        return [a for a in self.agents.values() if a.parent == aid]

    def _descendant(self, aid, ancestor) -> bool:
        while aid in self.agents:
            aid = self.agents[aid].parent
            if aid == ancestor:
                return True
        return False

    def _find(self, key: str, among):
        key = (key or "").strip()
        for a in among:
            if a.id == key:
                return a
        low = key.lower()
        hits = [a for a in among if a.name.lower() == low]
        live = [a for a in hits if a.status in ACTIVE + ("done",)]
        return (live or hits or [None])[-1]

    def _unique_name(self, name: str) -> str:
        base = re.sub(r"\s+", "-", (name or "helper").strip())[:40] or "helper"
        taken = {a.name for a in self.agents.values()} | {ROOT_NAME}
        out, n = base, 2
        while out in taken:
            out, n = f"{base}-{n}", n + 1
        return out

    # ------------------------------------------------------------ tools

    def _make_tools(self, caller: str):
        from claude_agent_sdk import tool

        hub = self
        prefix = "mcp__app__" if caller == ROOT else "mcp__hub__"

        props = {"name": {"type": "string", "description": "Short name, e.g. 'clock' or 'coder'."},
                 "task": {"type": "string", "description": "The full, standalone task."},
                 "why": {"type": "string", "description": "One line shown in the approval popup."},
                 "agent_type": {"type": "string", "description": "Optional: an agent type from "
                                ".claude/agents/ (e.g. researcher, coder, reviewer). Its instructions "
                                "and tool list are used. Omit for a general helper."}}
        if caller == ROOT:
            props["notify_when_done"] = {
                "type": "boolean", "description": "Default false. Set true ONLY when the user asked to be "
                "told when it's done ('tell me when it's done', 'let me know'). Then its result comes to "
                "you as a turn you answer out loud. Otherwise results arrive silently in the background "
                "and you report them only when the user asks."}
        result_note = (
            "Its result (or failure) is delivered to you silently in the background: nothing is shown or "
            "spoken, and you must not announce it. Report it only when the user asks (status, 'what did "
            "the X agent say'), using list_agents / get_agent_result if needed."
            if caller == ROOT else
            "When it finishes, its result arrives automatically as a message starting with "
            "'[agent <name> finished'.")

        @tool("spawn_agent",
              "Start a helper agent: its own Claude Code session that works on `task` in the background, "
              "shown to the user in the app's agent view. Use this (not the built-in Agent/Task tool) "
              "whenever the user asks for a helper agent or a long task should run in the background, "
              "in the same folder. The user must approve it first (popup or voice), so give a one-line "
              "`why`. Returns the new agent's id at once; do not poll or wait. " + result_note +
              " Write `task` so it stands alone: goal, folder, constraints, what to return.",
              {"type": "object", "properties": props, "required": ["name", "task", "why"]})
        async def spawn_agent(args):
            return await hub._spawn(caller, args.get("name") or "helper", args.get("task") or "",
                                    args.get("why") or "", agent_type=args.get("agent_type") or None,
                                    notify=caller == ROOT and _truthy(args.get("notify_when_done")))

        @tool("message_agent",
              "Send a message to another agent: to='parent', or the id or name of one of your children "
              "or siblings. It arrives in their session as a new message. Replies (if any) come back "
              "the same way.", {"to": str, "text": str})
        async def message_agent(args):
            return await hub._message(caller, args.get("to") or "", args.get("text") or "")

        @tool("list_agents", "List all helper agents in the tree with id, parent, status and current "
              "activity.", {})
        async def list_agents(_args):
            if not hub.agents:
                return _ok("No helper agents.")
            lines = []
            for a in sorted(hub.agents.values(), key=lambda a: a.created):
                me = " (you)" if a.id == caller else ""
                lines.append(f"{'  ' * (a.depth - 1)}- {a.id} '{a.name}'{me} parent={hub._name_of(a.parent)} "
                             f"status={a.status} activity={a.activity[:80]!r}")
            return _ok("\n".join(lines))

        @tool("get_agent_result", "Get a helper agent's status and result (or latest output) by id or "
              "name.", {"id": str})
        async def get_agent_result(args):
            a = hub._find(args.get("id"), hub.agents.values())
            if not a:
                return _err(f"No agent {args.get('id')!r}.")
            body = a.result or (f"(no result yet; latest: {a.last_text[:500]})" if a.last_text else "(no result yet)")
            direct = [m for m in a.messages if m.get("kind") in ("user", "user_reply")]
            if direct:
                body += "\n\nDirect exchanges with the user (in the agent view):\n" + "\n".join(
                    f"- {'user' if m['kind'] == 'user' else a.name}: {m['text'][:300]}" for m in direct[-10:])
            kind = f" type={a.agent_type}" if a.agent_type else ""
            return _ok(f"{a.id} '{a.name}'{kind} status={a.status}\ntask: {a.task[:300]}\n{body}")

        @tool("stop_agent", "Stop one of your helper agents (and its helpers) by id or name.", {"id": str})
        async def stop_agent(args):
            a = hub._find(args.get("id"), hub.agents.values())
            if not a:
                return _err(f"No agent {args.get('id')!r}.")
            if caller != ROOT and not hub._descendant(a.id, caller):
                return _err("You can only stop your own helpers.")
            await hub._stop(a.id, by=hub._name_of(caller))
            return _ok(f"Stopped {a.id} '{a.name}'.")

        tools = [spawn_agent, message_agent, list_agents, get_agent_result, stop_agent]

        if caller == ROOT:
            @tool("notify_when_done",
                  "Use when the user asks to be told when an ALREADY RUNNING helper is done ('tell me when "
                  "it's done', 'let me know when the coder finishes'). Flips that helper's notify flag, so "
                  "its result comes to you as a turn you answer out loud with the speak tool instead of a "
                  "silent update. `agent` is the helper's id or name; on=false turns it back off. If it "
                  "has already finished, you get its result now: tell the user.",
                  {"type": "object", "properties": {
                      "agent": {"type": "string", "description": "The helper's id or name."},
                      "on": {"type": "boolean", "description": "Default true."}},
                   "required": ["agent"]})
            async def notify_when_done(args):
                return hub._set_notify(args.get("agent") or "", args.get("on", True) is not False
                                       and _truthy(args.get("on", True)))

            tools.append(notify_when_done)
        return tools

    def _set_notify(self, key: str, on: bool = True) -> dict:
        """4.2: the user asked (later) to be told when a running helper is done. Only results that reach
        the orchestrator can be spoken, so for a sub-helper the flag goes on its top-level ancestor."""
        a = self._find(key, self.agents.values())
        if not a:
            return _err(f"No agent {key!r}. Use list_agents to see the helpers.")
        top = a
        while top.parent in self.agents:
            top = self.agents[top.parent]
        top.notify = bool(on)
        top.log("note", "You'll be told when it's done" if on else "No spoken report when done")
        self._emit()
        via = "" if top is a else f" (it's a helper of '{top.name}', so you'll hear when '{top.name}' is done)"
        if not on:
            return _ok(f"OK: '{top.name}' will report silently again.")
        if top.status in ACTIVE:
            return _ok(f"OK: when '{top.name}' finishes, its result comes to you as a turn you answer out "
                       f"loud{via}. Tell the user you'll let them know.")
        body = top.result or "(no result)"
        return _ok(f"'{top.name}' has already {'finished' if top.status == 'done' else top.status}{via}. "
                   f"Its result: {body[:RESULT_CHARS]}\nTell the user now, out loud, in a sentence or two.")

    async def _spawn(self, caller: str, name: str, task: str, why: str, agent_type: str | None = None,
                     notify: bool = False, approved: bool = False):
        s = self.engine.settings
        max_depth = int(s.get("max_agent_depth", 3) or 0)
        max_agents = int(s.get("max_agents", 6) or 0)
        if caller != ROOT and caller not in self.agents:
            return _err("You are no longer running.")
        if not task.strip():
            return _err("Give the helper a task.")
        if agent_type and not load_agent_type(self.engine.chat["cwd"], agent_type):
            agent_type = None     # unknown type: fall back to a general helper rather than fail
        depth = self._depth_of(caller) + 1
        if depth > max_depth:
            return _err(f"Refused: the agent tree may be at most {max_depth} level(s) deep. Do the work "
                        "yourself instead.")
        active = [a for a in self.agents.values() if a.status in ACTIVE]
        if len(active) >= max_agents:
            return _err(f"Refused: at most {max_agents} helper agent(s) may run at once and "
                        f"{len(active)} are active. Wait for one to finish or do the work yourself.")
        self.counter += 1
        a = Agent(f"a{self.counter}", self._unique_name(name), caller, depth, task, why,
                  agent_type=agent_type, notify=notify)
        self.agents[a.id] = a
        self._emit()
        who = self._name_of(caller)
        auto = not approved and bool(s.get("auto_approve_helpers"))
        if auto:      # 4.1: the setting skips the popup; it's still logged and shown in the tree
            approved = True
            a.log("note", "Auto-approved (the “Auto-approve helper agents” setting is on)")
            print(f"auto-approved helper {a.id} '{a.name}' for {who}", flush=True)
        ok = True if approved else await self.engine._open_prompt({
            "kind": "permission", "tool": "spawn_agent",
            "label": f"Start helper agent '{a.name}'" + (f" ({agent_type})" if agent_type else ""),
            "detail": f"{who} wants a helper '{a.name}': {why or '(no reason given)'}\n\nTask: {task[:500]}",
            "agent": None if caller == ROOT else who})
        if self.agents.get(a.id) is not a or a.status == "stopped":
            self.agents.pop(a.id, None)
            self._emit()
            return _err("The helper was cancelled before it started.")
        if ok is not True:
            self.agents.pop(a.id, None)
            self._emit()
            why_not = ("The user said no." if ok is False else
                       f"The user did not approve. They said: {ok!r}" if isinstance(ok, str) else
                       "Nobody answered the approval popup in time.")
            return _err(f"{why_not} No helper was started. Carry on without it or ask the user.")
        a.status, a.activity = "running", "Starting…"
        a.turn_from = caller
        if caller in self.agents:      # R4: shows in the parent's agent view, click to open the child
            self.agents[caller].log("spawn", f"Started helper '{a.name}'", child=a.id)
        self._emit()
        asyncio.get_running_loop().create_task(self._start(a))
        if caller == ROOT and not notify:
            return _ok(f"Started helper {a.id} '{a.name}'. It works in the background. Its result will "
                       f"reach you silently; don't announce it, report it only when the user asks.")
        return _ok(f"Started helper {a.id} '{a.name}'. It works in the background; its result will "
                   f"arrive as a message when it finishes. Don't wait for it.")

    async def _message(self, caller: str, to: str, text: str):
        if not text.strip():
            return _err("Empty message.")
        parent = ROOT if caller == ROOT else self.agents[caller].parent if caller in self.agents else None
        if parent is None:
            return _err("You are no longer running.")
        sender = self._name_of(caller)
        if to.strip().lower() in ("parent", ROOT, ROOT_NAME) and caller != ROOT:
            target = parent
        else:
            among = self._children(caller)
            if caller != ROOT:
                among += [a for a in self._children(parent) if a.id != caller]
            hit = self._find(to, among)
            if not hit:
                return _err(f"No agent {to!r} among your parent, children and siblings.")
            target = hit.id
        if caller in self.agents:
            self.agents[caller].log("out", text, to=self._name_of(target))
        if target == ROOT:
            self.engine.send_background(
                f"[background message from agent {sender}; nothing is shown to the user. Reply with "
                f"message_agent if needed, don't speak] {text}")
            self._emit()
            return _ok("Delivered to the orchestrator.")
        err = await self._deliver(self.agents[target], f"[message from {sender}] {text}", caller)
        return _err(err) if err else _ok(f"Delivered to {self._name_of(target)}.")

    # ------------------------------------------------------------ sessions

    def _options(self, a: Agent):
        from claude_agent_sdk import (ClaudeAgentOptions, PermissionResultAllow, PermissionResultDeny,
                                      create_sdk_mcp_server)

        eng, hub = self.engine, self

        async def can_use_tool(name, tool_input, ctx):
            if name.startswith("mcp__hub__"):
                return PermissionResultAllow()
            if a.status == "stopped" or a.id not in hub.agents:
                return PermissionResultDeny(message="This agent was stopped.", interrupt=True)
            if eng.settings.get("full_access") and name != "AskUserQuestion":
                return PermissionResultAllow()
            return await eng._can_use_tool(name, tool_input, SimpleNamespace(agent_id=a.name))

        max_depth = int(eng.settings.get("max_agent_depth", 3) or 0)
        kind = load_agent_type(eng.chat["cwd"], a.agent_type) if a.agent_type else None
        prompt = (
            f"\n\n# You are a helper agent\n"
            f"You are helper agent '{a.name}' (id {a.id}), depth {a.depth} in a tree of agents run by a "
            f"voice assistant app. Your parent is '{self._name_of(a.parent)}'. You cannot talk to the "
            f"user directly and you have no voice: work autonomously on your task. When you are done, "
            f"end with a concise final message that is your result (the key facts, file paths, what you "
            f"changed); the app delivers it to your parent automatically.\n"
            f"Hub tools: mcp__hub__spawn_agent(name, task, why) starts a helper of your own (the user "
            f"must approve; only for clearly separable sub-work; the tree is at most {max_depth} deep); "
            f"its result arrives as a message '[agent <name> finished] ...'. "
            f"mcp__hub__message_agent(to, text) with to='parent' or a child's or sibling's id/name. "
            f"mcp__hub__list_agents, mcp__hub__get_agent_result(id), mcp__hub__stop_agent(id).\n"
            f"Messages from other agents arrive as user messages starting with '[message from ...]'. "
            f"Answer a question from another agent with message_agent.\n"
            f"Confirm nothing with the user; if something destructive or ambiguous comes up, stop and "
            f"say so in your result instead.")
        if kind and kind["prompt"]:
            prompt += f"\n\n# Your role: {kind['name']}\n{kind['prompt']}"
        try:
            from app_info import helper_block
            prompt += "\n\n" + helper_block(eng)
        except Exception:
            pass
        extra = {}
        if kind and kind["tools"]:
            extra["tools"] = kind["tools"]       # built-in tools only; the hub MCP tools stay available
        return ClaudeAgentOptions(
            **extra,
            cwd=eng.chat["cwd"],
            model=eng.settings.get("model") or (kind or {}).get("model"),
            system_prompt={"type": "preset", "preset": "claude_code", "append": prompt},
            mcp_servers={"hub": create_sdk_mcp_server("hub", tools=self._make_tools(a.id))},
            strict_mcp_config=True,          # no kokoro-tts: helpers never speak
            setting_sources=["user", "project", "local"],
            allowed_tools=[],
            can_use_tool=can_use_tool,
            env={"ENABLE_TOOL_SEARCH": "false"},
            resume=a.session_id,
            permission_mode="bypassPermissions" if eng.settings.get("full_access") else None,
        )

    async def _connect(self, a: Agent):
        """Open the helper's session (resuming it if it was closed after finishing). Call under a.lock."""
        if a.client:
            return a.client
        from claude_agent_sdk import ClaudeSDKClient

        client = ClaudeSDKClient(options=self._options(a))
        await client.connect()
        a.client = client
        a.reader = asyncio.get_running_loop().create_task(self._read(a, client))
        return client

    async def _start(self, a: Agent):
        try:
            async with a.lock:
                if a.status == "stopped":
                    return
                client = await self._connect(a)
                a.log("task", a.task, **{"from": self._name_of(a.parent)})
                a.activity = "Working…"
                self._emit()
                await client.query(f"Your task (from {self._name_of(a.parent)}):\n{a.task}")
        except Exception as e:
            traceback.print_exc()
            await self._fail(a, f"could not start: {e}")

    async def _deliver(self, a: Agent, text: str, sender: str, shown: str | None = None) -> str | None:
        """Send a new user message into a helper's session. Returns an error string or None.
        The user (R4) may also reach stopped/failed agents, as long as there's a session to resume."""
        if a.status in ("stopped", "error") and not (sender == USER and a.session_id):
            return f"{a.name} is {a.status}."
        if a.status == "waiting_approval":
            return f"{a.name} hasn't started yet (waiting for approval)."
        try:
            async with a.lock:
                client = await self._connect(a)
                a.status, a.turn_from, a.ended = "running", sender, None
                if sender == USER:
                    a.log("user", shown or text)
                    a.activity = "Reading your message…"
                else:
                    a.log("in", text, **{"from": self._name_of(sender)})
                self._emit()
                await client.query(text)
        except Exception as e:
            traceback.print_exc()
            return f"Could not reach {a.name}: {e}"
        return None

    async def _read(self, a: Agent, client):
        try:
            async for msg in client.receive_messages():
                try:
                    await self._on_message(a, msg)
                except Exception:
                    traceback.print_exc()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            traceback.print_exc()
            if a.client is client:
                await self._fail(a, f"session stopped: {e}")

    async def _on_message(self, a: Agent, msg):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        if isinstance(msg, ResultMessage):
            if msg.session_id:
                a.session_id = msg.session_id
            a.cost += float(msg.total_cost_usd or 0)
            if a.status not in ACTIVE:
                return
            if msg.is_error and msg.subtype != "success":
                await self._fail(a, f"stopped: {msg.subtype} {msg.result or ''}".strip())
                return
            out = (msg.result or a.last_text or "").strip() or "(no output)"
            if a.turn_from == USER and a.reported:
                a.log("user_reply", out)       # R4: a reply to the user's direct message
                a.status, a.activity, a.ended = "done", "Replied to you", time.time()
                self._emit()
                asyncio.get_running_loop().create_task(self._close_if_done(a))
                return
            a.result = out
            await self._turn_done(a)
            return
        if not isinstance(msg, AssistantMessage):
            return
        sub = bool(getattr(msg, "parent_tool_use_id", None))
        for block in msg.content:
            if isinstance(block, ToolUseBlock):
                label = _label(block.name, block.input)
                a.activity = ("Subagent: " if sub else "") + label
                if not sub:
                    a.log("tool", label, detail=_detail(block.name, block.input))
            elif isinstance(block, TextBlock) and block.text.strip() and not sub:
                a.last_text = block.text.strip()
                a.activity = a.last_text.splitlines()[0][:160]
                a.log("text", a.last_text)
        if a.status == "idle":
            a.status = "running"
        self._emit()

    async def _turn_done(self, a: Agent):
        if any(c.status in ACTIVE for c in self._children(a.id)):
            a.status, a.activity = "idle", "Waiting for its helpers"
            self._emit()
            return
        a.status = "done"
        a.activity = "Finished"
        a.ended = time.time()
        a.log("result", a.result)
        if not a.reported or a.turn_from == a.parent:
            a.reported = True
            await self._report(a, f"[agent {a.name} finished] {a.result[:RESULT_CHARS]}")
        self._emit()
        asyncio.get_running_loop().create_task(self._close_if_done(a))

    async def _report(self, a: Agent, text: str):
        if a.parent == ROOT:
            head, _, rest = text.partition("] ")
            if a.notify:
                hint = (" - the user asked to be told when it's done: tell them the result out loud with "
                        "the speak tool, in a sentence or two")
            else:
                hint = (" - background update, not shown to the user: reply to this update without "
                        "speaking and report it only when the user asks; when the user next talks to you, "
                        "answer out loud as usual")
            self.engine.send_background(f"{head}{hint}] {rest}", notify=a.notify)
        elif a.parent in self.agents:
            parent = self.agents[a.parent]
            asyncio.get_running_loop().create_task(self._deliver(parent, text, a.id))

    async def _close_if_done(self, a: Agent):
        """A finished helper's session is closed to free its process; a later message resumes it."""
        await asyncio.sleep(1)
        async with a.lock:
            if a.status == "done":
                await self._close(a)

    async def _close(self, a: Agent):
        reader, client = a.reader, a.client
        a.reader = a.client = None
        if reader and reader is not asyncio.current_task():
            reader.cancel()
        if client:
            try:
                await asyncio.wait_for(client.disconnect(), 5)
            except Exception:
                pass

    async def _fail(self, a: Agent, why: str):
        if a.status in ("stopped", "error"):
            return
        a.status, a.activity, a.ended = "error", why[:160], time.time()
        a.result = a.result or f"Failed: {why}"
        a.log("error", why)
        self._emit()
        await self._report(a, f"[agent {a.name} failed] {why}")
        asyncio.get_running_loop().create_task(self._close(a))

    async def _stop(self, aid: str, by: str):
        a = self.agents.get(aid)
        if not a:
            return
        for c in self._children(aid):
            await self._stop(c.id, by)
        was_active = a.status in ACTIVE
        a.status, a.activity, a.ended = "stopped", f"Stopped by {by}", time.time()
        a.log("stopped", f"Stopped by {by}")
        self._emit()
        if a.client:
            try:
                await asyncio.wait_for(a.client.interrupt(), 3)
            except Exception:
                pass
        await self._close(a)
        if was_active and by == "the user" and a.parent == ROOT:
            self.engine.send_background(f"[agent {a.name} was stopped by the user - background update, "
                                        f"stay silent]")
