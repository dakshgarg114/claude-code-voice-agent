"""Items 9 + 11: multi-agent orchestration; 4.3: helpers run detached and survive app restarts.

The voice agent (the Engine's main session) is the root of a tree of helper agents. Every helper is
its own Claude Code session, run by a detached process (app/agent_runner.py, its own process session)
so it keeps working when the app quits or crashes. Its state, transcript and session id are kept in
<data dir>/agents/<id>/ (agent.json written here, runner.json + log.jsonl by the runner), and the app
talks to the runner over a local socket. When the app starts again it reattaches to runners that are
still running; helpers that died while the app was down are never resumed automatically: a popup per
helper asks "Continue from where it left off?" (Continue / Discard).

The app is the message hub: agents talk to their parent, children and siblings through hub tools, and
every new agent needs the user's approval first (a popup answered by click or voice), unless the
"Auto-approve helper agents" setting is on (4.1).

Tools (same set for every agent, bound to the calling agent):
  root (orchestrator):  mcp__app__spawn_agent, mcp__app__message_agent, mcp__app__list_agents,
                        mcp__app__get_agent_result, mcp__app__stop_agent, mcp__app__notify_when_done
  helpers:              mcp__hub__spawn_agent ... (an SDK MCP server "hub" inside each runner whose
                        calls come back here as requests)

When a helper finishes (a turn ends and it has no active children) its result goes to its parent
automatically. For the root (R1) that is engine.send_background(...): a silent background turn the
orchestrator receives as context (nothing shown, nothing spoken), queued until it is idle. Only when
notify is set (spawn with notify_when_done=true, or the notify_when_done tool later) is it a turn the
orchestrator answers out loud.
"""

import asyncio
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import tools_catalog

ROOT = "root"
ROOT_NAME = "orchestrator"
USER = "user"            # R4: the user, writing to an agent directly from its agent view
USER_TAG = "[Message from the user directly, not from the orchestrator]"
ACTIVE = ("waiting_approval", "running", "idle")
FINISHED = ("done", "error", "stopped")      # 8.3: these can be archived
MAX_RETRIES = 3                              # 8.3: a runner whose CLI dies mid-turn is resumed this often
RETRY_PROMPT = ("[Your Claude Code process stopped unexpectedly and the app restarted it (retry {n} of {max}). "
                "Continue where you left off; when you're done, end with your result as usual.]")
MAX_LOG = 400
RESULT_CHARS = 4000
RUNNER = Path(__file__).resolve().parent / "agent_runner.py"
CONTINUE_PROMPT = ("[The voice app was restarted and your work was interrupted. Continue where you left off "
                   "with your task; when you're done, end with your result as usual.]")


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on")


def _detail(name: str, inp: dict) -> str:
    from labels import tool_detail
    return tool_detail(name, inp or {})


def _label(name: str, inp: dict) -> str:
    from labels import tool_label
    return tool_label(name, inp or {})


def _write_json(path: Path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _json_schema(schema) -> dict:
    """An SDK tool's input schema as plain JSON schema (simple {"name": str} dicts are converted)."""
    if isinstance(schema, dict) and schema.get("type") == "object":
        return schema
    types = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}
    props = {k: {"type": types.get(v, "string")} for k, v in (schema or {}).items()}
    return {"type": "object", "properties": props, "required": list(props)}


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _is_runner(pid, adir) -> bool:
    """pid is alive and is our agent runner for this folder (not a reused pid)."""
    if not _pid_alive(pid):
        return False
    try:
        out = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(int(pid))], capture_output=True,
                             text=True, timeout=3).stdout
    except Exception:
        return True
    return "agent_runner.py" in out and str(adir) in out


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
    META = ("id", "name", "parent", "depth", "task", "why", "agent_type", "notify", "status", "activity",
            "result", "last_text", "created", "ended", "session_id", "reported", "turn_from", "cost",
            "run_id", "handled", "archived", "paused", "chat_id", "model", "archived_at", "retries")

    def __init__(self, aid, name, parent, depth, task, why, agent_type=None, notify=False):
        self.id, self.name, self.parent, self.depth = aid, name, parent, depth
        self.task, self.why = task, why
        self.agent_type = agent_type      # R5: a .claude/agents/ type, or None for a general helper
        self.notify = bool(notify)        # R1/4.2: the user asked to be told when it's done
        self.status = "waiting_approval"
        self.activity = "Waiting for your approval"
        self.result = None
        self.last_text = ""
        self.messages: list[dict] = []
        self.created = time.time()
        self.ended = None
        self.session_id = None
        self.lock = asyncio.Lock()
        self.reported = False
        self.turn_from = None
        self.cost = 0.0
        # 4.3: the detached runner
        self.run_id = None               # the current runner launch (None = no runner expected)
        self.handled = 0                 # last runner turn whose result was processed
        self.proc = None                 # Popen, when this app process started the runner
        self.link = None                 # task reading the runner's socket
        self.writer = None
        self.token = None
        self.archived = False            # dropped from the tree (its chat was deleted / replaced)
        self.archived_at = None          # 8.3: the user archived it (Agents > Archived; still openable)
        self.retries = 0                 # 8.3: crash retries in a row (reset by a finished turn)
        self.paused = None               # 4.4: {"reset": epoch, "text"} while paused by a usage limit
        self.prompt_id = None            # an open "continue?" popup
        self.chat_id = None              # 5.4: the chat whose orchestrator (root) owns this tree
        self.inbox: list = []            # 5.5: messages that arrived mid-turn: (text, sender), sent next
        self.model = None                # 5.6: the Claude model it runs on (None = default)
        self.sink = None                 # appends transcript entries to log.jsonl
        self.seen: set = set()

    def log(self, kind: str, text: str, **extra):
        entry = {"u": uuid.uuid4().hex[:12], "t": time.time(), "kind": kind, "text": str(text)[:2000], **extra}
        self.add(entry)
        if self.sink:
            try:
                self.sink(entry)
            except Exception:
                traceback.print_exc()

    def add(self, entry: dict):
        u = entry.get("u")
        if u and u in self.seen:
            return
        if u:
            self.seen.add(u)
        self.messages.append(entry)
        del self.messages[:-MAX_LOG]

    def meta(self) -> dict:
        return {k: getattr(self, k) for k in self.META}

    def main_messages(self, n=None):
        msgs = [m for m in self.messages if not m.get("sub")]
        return msgs[-n:] if n else msgs

    def internal(self) -> list[dict]:
        """4.6: the sub-agents this helper started itself with the Task/Agent tool (from its stream)."""
        subs, order = {}, []
        for m in self.messages:
            sid = m.get("sub_start")
            if sid and sid not in subs:
                subs[sid] = {"id": f"{self.id}#{sid}", "sub": sid, "parent": self.id, "internal": True,
                             "name": (m.get("text") or "").replace("Started sub-agent: ", "") or "sub-agent",
                             "agent_type": m.get("subagent_type"), "prompt": m.get("prompt") or m.get("detail") or "",
                             "status": "running", "activity": "Starting…", "created": m.get("t", 0), "ended": None}
                order.append(sid)
                continue
            sid = m.get("sub")
            if sid in subs:
                n = subs[sid]
                if m.get("kind") == "sub_done":
                    st = m.get("status") or "completed"
                    n["status"] = "done" if st == "completed" else "stopped" if st in ("killed", "stopped") else "error"
                    n["activity"], n["ended"] = (m.get("text") or "").splitlines()[0][:160] if m.get("text") else st, m.get("t")
                elif n["status"] == "running":
                    n["activity"] = (m.get("text") or "").splitlines()[0][:160] if m.get("text") else n["activity"]
        out = []
        for sid in order:
            n = subs[sid]
            if n["status"] == "running" and self.status not in ACTIVE:
                n["status"] = "done" if self.status == "done" else "stopped"   # parent finished without a report
            out.append(n)
        return out

    def internal_detail(self, sid: str) -> dict | None:
        node = next((n for n in self.internal() if n["sub"] == sid), None)
        if not node:
            return None
        msgs = [{"kind": "task", "text": node["prompt"] or node["name"], "from": self.name}]
        for m in self.messages:
            if m.get("sub") == sid:
                if m.get("kind") == "sub_done":
                    msgs.append({**m, "kind": "result" if node["status"] == "done" else "error"})
                else:
                    msgs.append(m)
        return {**node, "task": node["prompt"], "messages": msgs, "parent_name": self.name, "depth": self.depth + 1}

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "parent": self.parent, "depth": self.depth,
                "agent_type": self.agent_type, "notify": self.notify, "status": self.status,
                "activity": self.activity, "task": self.task, "why": self.why,
                "result": self.result, "messages": self.main_messages(20), "created": self.created,
                "ended": self.ended, "cost": round(self.cost, 4), "paused": self.paused,
                "chat_id": self.chat_id, "model": self.model, "internal": self.internal(),
                "archived_at": self.archived_at, "retries": self.retries}

    def detail(self, name_of) -> dict:
        """R4: everything the agent view shows (the full transcript)."""
        return {**self.public(), "messages": self.main_messages(), "parent_name": name_of(self.parent)}


class AgentHub:
    def __init__(self, engine):
        self.engine = engine
        self.agents: dict[str, Agent] = {}
        self.counter = 0
        root = getattr(engine, "agents_dir", None)
        if root is None:
            import paths
            root = paths.DATA_DIR / "agents"
        self.root = Path(root)
        self._saved: dict[str, str] = {}
        self._tools_cache: dict[str, dict] = {}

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
        agent_id = str(agent_id)
        if "#" in agent_id:                      # 4.6: an internal sub-agent, "<agent id>#<tool use id>"
            aid, _, sid = agent_id.partition("#")
            a = self.agents.get(aid)
            d = a.internal_detail(sid) if a else None
            return {**d, "id": agent_id} if d else None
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

    # ------------------------------------------------------------ 8.3: archive

    def _subtree(self, a: Agent) -> list:
        out = [a]
        for c in self._children(a.id):
            out += self._subtree(c)
        return out

    def archive(self, agent_id: str, on: bool = True) -> dict:
        """Archive (or unarchive) a finished helper and its helpers. Archived ones stay openable."""
        a = self.agents.get(str(agent_id))
        if not a:
            return {"ok": False, "error": "No such agent."}
        group = self._subtree(a) if on else [a] + [x for x in self._subtree(a)[1:] if x.archived_at]
        if on and any(x.status not in FINISHED for x in group):
            return {"ok": False, "error": "Only finished, failed or stopped agents (and their helpers) can be archived."}
        if not on:                                   # unarchiving a child brings its archived parents back too
            p = self.agents.get(a.parent)
            while p is not None:
                group.append(p)
                p = self.agents.get(p.parent)
        t = time.time()
        for x in group:
            x.archived_at = t if on else None
        self._emit()
        return {"ok": True, "count": len(group)}

    def archive_finished(self, chat_id: str | None = None) -> dict:
        """'Archive all finished': every top-level finished tree (of this chat) with nothing still working."""
        n = 0
        for a in list(self.agents.values()):
            if a.archived_at or (chat_id and a.chat_id not in (None, chat_id)) or a.parent in self.agents:
                continue
            group = self._subtree(a)
            if all(x.status in FINISHED for x in group):
                t = time.time()
                for x in group:
                    if not x.archived_at:
                        x.archived_at, n = t, n + 1
        self._emit()
        return {"ok": True, "count": n}

    def delete(self, agent_id: str) -> dict:
        """Delete an archived agent and its helpers for good (the UI asks first)."""
        import shutil
        a = self.agents.get(str(agent_id))
        if not a:
            return {"ok": False, "error": "No such agent."}
        group = self._subtree(a)
        if not a.archived_at or any(x.status not in FINISHED for x in group):
            return {"ok": False, "error": "Archive it first (only finished agents can be deleted)."}
        for x in group:
            self.agents.pop(x.id, None)
            self._saved.pop(x.id, None)
            self._tools_cache.pop(x.id, None)
            shutil.rmtree(self._adir(x), ignore_errors=True)
        self._emit()
        return {"ok": True, "count": len(group)}

    def stop_from_ui(self, agent_id: str) -> bool:
        if agent_id not in self.agents:
            return False
        asyncio.run_coroutine_threadsafe(self._stop(agent_id, by="the user"), self.engine.loop)
        return True

    def _chat_of(self, caller) -> str | None:
        """5.4: the chat a caller belongs to (the root: the chat of the current context)."""
        if caller == ROOT or caller is None:
            return (getattr(self.engine, "chat", None) or {}).get("id")
        a = self.agents.get(caller)
        return a.chat_id if a else None

    def _visible(self, caller) -> list:
        """The agents a caller can see and address: those of its own chat (legacy ones without a chat
        are visible everywhere)."""
        cid = self._chat_of(caller)
        return [a for a in self.agents.values() if a.chat_id in (None, cid) or cid is None]

    async def stop_chat(self, chat_id: str):
        """5.4: a chat was deleted: stop and archive its helpers."""
        agents = [a for a in self.agents.values() if a.chat_id == chat_id]
        for a in agents:
            self.agents.pop(a.id, None)
            if a.status in ACTIVE + ("interrupted", "paused"):
                a.status, a.activity, a.ended = "stopped", "Stopped (chat deleted)", time.time()
            a.archived = True
            self._resolve_continue(a)
        await asyncio.gather(*(self._close(a, stop=True) for a in agents), return_exceptions=True)
        for a in agents:
            self._save(a, force=True)
        self._emit()

    async def stop_all(self):
        """Chat switch: stop every helper (their runners too), archive them and clear the tree."""
        agents = list(self.agents.values())
        self.agents.clear()
        for a in agents:
            if a.status in ACTIVE + ("interrupted", "paused"):
                a.status, a.activity, a.ended = "stopped", "Stopped (new chat)", time.time()
            a.archived = True
            self._resolve_continue(a)
        await asyncio.gather(*(self._close(a, stop=True) for a in agents), return_exceptions=True)
        for a in agents:
            self._save(a)
        self._emit()

    async def detach_all(self):
        """4.3: the app is quitting: let go of every runner (they keep working) and save the tree."""
        for a in list(self.agents.values()):
            if a.link:
                a.link.cancel()
                a.link = None
            if a.writer:
                try:
                    a.writer.close()
                except Exception:
                    pass
                a.writer = None
            self._save(a, force=True)

    # ------------------------------------------------------------ helpers

    def _takes(self, fn, arg: str) -> bool:
        import inspect
        try:
            return arg in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False

    def _to_root(self, chat_id, text: str, notify: bool = False):
        """Deliver to the orchestrator of the chat that owns the agent (5.4)."""
        fn = self.engine.send_background
        if self._takes(fn, "chat_id"):
            fn(text, notify=notify, chat_id=chat_id)
        else:                         # test doubles without chat routing
            fn(text, notify=notify)

    async def _prompt(self, a, data: dict):
        fn = self.engine._open_prompt
        if self._takes(fn, "chat_id"):
            return await fn(data, chat_id=a.chat_id)
        return await fn(data)

    def _emit(self):
        for a in list(self.agents.values()):
            self._save(a)
        try:
            self.engine.emit({"type": "agents", "tree": self.tree()})
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 4.3: persistence

    def _adir(self, a: Agent) -> Path:
        return self.root / a.id

    def _save(self, a: Agent, force=False):
        try:
            data = json.dumps(a.meta(), indent=1)
            if not force and self._saved.get(a.id) == data:
                return
            d = self._adir(a)
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / "agent.json.tmp"
            tmp.write_text(data)
            tmp.replace(d / "agent.json")
            self._saved[a.id] = data
        except Exception:
            traceback.print_exc()

    def _attach_sink(self, a: Agent):
        path = self._adir(a) / "log.jsonl"

        def sink(entry):
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        a.sink = sink

    def _new_agent(self, *args, **kw) -> Agent:
        a = Agent(*args, **kw)
        self._attach_sink(a)
        return a

    def _name_of(self, aid) -> str:
        if aid == USER:
            return "the user"
        return ROOT_NAME if aid in (ROOT, None) else (self.agents[aid].name if aid in self.agents else aid)

    def _depth_of(self, aid) -> int:
        return 0 if aid == ROOT else self.agents[aid].depth

    def _children(self, aid):
        if aid == ROOT:                  # 5.4: each chat's orchestrator only has its own helpers
            return [a for a in self._visible(ROOT) if a.parent == ROOT]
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

    def _clean_name(self, name: str) -> str:
        return re.sub(r"\s+", "-", (name or "helper").strip())[:40] or "helper"

    def _unique_name(self, name: str) -> str:
        base = self._clean_name(name)
        taken = {a.name for a in self.agents.values()} | {ROOT_NAME}
        out, n = base, 2
        while out in taken:
            out, n = f"{base}-{n}", n + 1
        return out

    def _name_clash(self, name: str, caller) -> str | None:
        """5.5: an existing agent with this name. Running ones are an error (message it instead);
        finished ones make the new agent's name explicitly different (returned in the tool result)."""
        base = self._clean_name(name)
        if base == ROOT_NAME:
            return f"'{ROOT_NAME}' is reserved. Pick another name."
        for a in self._visible(caller):
            if a.name == base and a.status in ACTIVE + ("paused", "interrupted"):
                return (f"An agent named '{base}' ({a.id}) is already {a.status}. Send it a message with "
                        f"message_agent instead, stop it first, or pick a different name.")
        return None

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
                                "and tool list are used. Omit for a general helper."},
                 "model": {"type": "string", "description": "Optional Claude model for the helper: opus, "
                           "sonnet, haiku or fable (or a full model id). Omit to use the default. Use it "
                           "when the user asks for a model, e.g. haiku for quick, cheap jobs."}}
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
                                    notify=caller == ROOT and _truthy(args.get("notify_when_done")),
                                    model=(args.get("model") or "").strip() or None)

        @tool("message_agent",
              "Send a message to another agent: to='parent', or the id or name of one of your children "
              "or siblings. It arrives in their session as a new message. Replies (if any) come back "
              "the same way.", {"to": str, "text": str})
        async def message_agent(args):
            return await hub._message(caller, args.get("to") or "", args.get("text") or "")

        @tool("list_agents", "List all helper agents in the tree with id, parent, status and current "
              "activity.", {})
        async def list_agents(_args):
            mine = hub._visible(caller)
            if not mine:
                return _ok("No helper agents.")
            lines = []
            for a in sorted(mine, key=lambda a: a.created):
                me = " (you)" if a.id == caller else ""
                lines.append(f"{'  ' * (a.depth - 1)}- {a.id} '{a.name}'{me} parent={hub._name_of(a.parent)} "
                             f"status={a.status} model={a.model or 'default'} activity={a.activity[:80]!r}")
            return _ok("\n".join(lines))

        @tool("get_agent_result", "Get a helper agent's status and result (or latest output) by id or "
              "name.", {"id": str})
        async def get_agent_result(args):
            a = hub._find(args.get("id"), hub._visible(caller))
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
            a = hub._find(args.get("id"), hub._visible(caller))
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
                     notify: bool = False, approved: bool = False, model: str | None = None):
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
        clash = self._name_clash(name, caller)
        if clash:
            return _err(f"Refused: {clash}")
        self.counter += 1
        while (self.root / f"a{self.counter}").exists():     # ids stay unique across restarts
            self.counter += 1
        wanted = self._clean_name(name)
        a = self._new_agent(f"a{self.counter}", self._unique_name(name), caller, depth, task, why,
                            agent_type=agent_type, notify=notify)
        renamed = (f" The name '{wanted}' was taken by an earlier, finished helper, so this one is called "
                   f"'{a.name}'." if a.name != wanted else "")
        a.chat_id = self._chat_of(caller)
        a.model = self._norm_model(model)
        self.agents[a.id] = a
        self._emit()
        who = self._name_of(caller)
        auto = not approved and bool(s.get("auto_approve_helpers"))
        if auto:      # 4.1: the setting skips the popup; it's still logged and shown in the tree
            approved = True
            a.log("note", "Auto-approved (the “Auto-approve helper agents” setting is on)")
            print(f"auto-approved helper {a.id} '{a.name}' for {who}", flush=True)
        ok = True if approved else await self._prompt(a, {
            "kind": "permission", "tool": "spawn_agent",
            "label": f"Start helper agent '{a.name}'" + (f" ({agent_type})" if agent_type else "")
                     + (f" on {a.model}" if a.model else ""),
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
            return _ok(f"Started helper {a.id} '{a.name}'.{renamed} It works in the background. Its result "
                       f"will reach you silently; don't announce it, report it only when the user asks.")
        return _ok(f"Started helper {a.id} '{a.name}'.{renamed} It works in the background; its result will "
                   f"arrive as a message when it finishes. Don't wait for it. You are only finished when "
                   f"all your helpers have reported back: their results wake you up automatically.")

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
            self._to_root(self._chat_of(caller),
                          f"[background message from agent {sender}; nothing is shown to the user. Reply with "
                          f"message_agent if needed, don't speak] {text}")
            self._emit()
            return _ok("Delivered to the orchestrator.")
        err = await self._deliver(self.agents[target], f"[message from {sender}] {text}", caller)
        return _err(err) if err else _ok(f"Delivered to {self._name_of(target)}.")

    # ------------------------------------------------------------ sessions (4.3: detached runners)

    def _system_append(self, a: Agent) -> str:
        eng = self.engine
        max_depth = int(eng.settings.get("max_agent_depth", 3) or 0)
        kind = load_agent_type(eng.chat["cwd"], a.agent_type) if a.agent_type else None
        # 8.1: the user's helper text (Settings > Context) or the short default; hub tools describe themselves
        who = (f"You are helper '{a.name}' (id {a.id}), depth {a.depth} of at most {max_depth}; your parent is "
               f"'{self._name_of(a.parent)}'.")
        role = f"# Your role: {kind['name']}\n{kind['prompt']}" if kind and kind["prompt"] else None
        import prompts
        prompt = "\n\n" + prompts.helper_append(eng, who, role)
        return prompt

    def _norm_model(self, model):
        if not model:
            return None
        m = str(model).strip().lower()
        for key in ("opus", "sonnet", "haiku", "fable"):
            if key in m and not m.startswith("claude-"):
                return key
        return None if m in ("default", "") else m

    def _model_id(self, model):
        """5.6: an alias (opus/sonnet/haiku/fable/default) or full id -> what Claude Code takes."""
        if not model or model == "default":
            return None
        try:
            from engine import MODEL_IDS
        except Exception:
            MODEL_IDS = {}
        return MODEL_IDS.get(str(model).lower(), model)

    def _spec(self, a: Agent, prompt: str | None) -> dict:
        eng = self.engine
        kind = load_agent_type(eng.chat["cwd"], a.agent_type) if a.agent_type else None
        try:
            from voice_agent import SAFE_TOOLS
        except Exception:
            SAFE_TOOLS = set()
        spec = {
            "id": a.id, "name": a.name, "run_id": a.run_id, "token": a.token, "cwd": eng.chat["cwd"],
            "model": self._model_id(a.model) or (kind or {}).get("model") or self._model_id(eng.settings.get("model")),
            "append": self._system_append(a),
            # 5.9: an explicit built-in set (Claude Code's default lacks Grep/Glob/WebFetch), minus what's
            # off in Settings > Tools; an agent type's own list is used as the base. Hub tools stay available.
            "tools": tools_catalog.enabled(eng.settings.get("disabled_tools"), (kind or {}).get("tools") or None),
            "full_access": bool(eng.settings.get("full_access")),
            "safe_tools": sorted(set(SAFE_TOOLS) | set(eng.settings.get("allow") or [])),
            "resume": a.session_id, "prompt": prompt,
            "hub_tools": [{"name": t.name, "description": t.description, "schema": _json_schema(t.input_schema)}
                          for t in self._make_tools(a.id)],
        }
        if os.environ.get("CVA_FAKE_CLAUDE"):          # tests: tests/fake_claude.py stands in for Claude
            spec["fake"] = os.environ["CVA_FAKE_CLAUDE"]
        return spec

    def _launch(self, a: Agent, prompt: str | None):
        """Start a detached runner for this agent (resuming its session if it has one)."""
        import paths

        d = self._adir(a)
        d.mkdir(parents=True, exist_ok=True)
        a.run_id, a.handled, a.token = uuid.uuid4().hex[:10], 0, secrets.token_urlsafe(18)
        spec_file = d / "spec.json"
        _write_json(spec_file, self._spec(a, prompt))
        os.chmod(spec_file, 0o600)
        try:
            (d / "runner.json").unlink()
        except OSError:
            pass
        with open(d / "runner.log", "ab") as logf:
            a.proc = subprocess.Popen([paths.python_exe(), str(RUNNER), str(d)], cwd=str(d),
                                      stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                                      start_new_session=True)
        self._save(a)
        a.link = asyncio.get_running_loop().create_task(self._link(a, a.run_id))

    def _runner_state(self, a: Agent) -> dict | None:
        st = _read_json(self._adir(a) / "runner.json")
        return st if st and st.get("run_id") == a.run_id else None

    def _runner_alive(self, a: Agent, st: dict | None = None) -> bool:
        if a.proc is not None and a.run_id:
            return a.proc.poll() is None
        st = st or self._runner_state(a)
        return bool(st and st.get("pid") and _is_runner(st["pid"], self._adir(a)))

    async def _link(self, a: Agent, run_id: str):
        """Read the runner's socket: transcript, activity, results, permission and hub requests."""
        if not a.token:                      # after a restart: the token is in the runner's spec
            a.token = (_read_json(self._adir(a) / "spec.json") or {}).get("token")
        try:
            while a.run_id == run_id:
                st = self._runner_state(a)
                if st and st.get("port"):
                    try:
                        reader, writer = await asyncio.open_connection("127.0.0.1", int(st["port"]), limit=2**22)
                    except OSError:
                        reader = writer = None
                    if writer is not None:
                        a.writer = writer
                        writer.write((json.dumps({"op": "hello", "token": a.token}) + "\n").encode())
                        try:
                            while True:
                                line = await reader.readline()
                                if not line:
                                    break
                                try:
                                    await self._on_runner(a, json.loads(line))
                                except Exception:
                                    traceback.print_exc()
                        except (ConnectionError, OSError):
                            pass
                        finally:
                            if a.writer is writer:
                                a.writer = None
                if a.run_id != run_id:
                    return
                if not self._runner_alive(a):
                    await self._runner_gone(a, run_id)
                    return
                await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            raise
        except Exception:
            traceback.print_exc()

    def _reload_log(self, a: Agent):
        try:
            lines = (self._adir(a) / "log.jsonl").read_text(encoding="utf-8").splitlines()[-MAX_LOG * 3:]
        except OSError:
            return
        fresh = []
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("u") not in a.seen:
                fresh.append(e)
        if fresh:
            for e in fresh:
                a.add(e)
            a.messages.sort(key=lambda m: m.get("t", 0))
            last = [m for m in a.messages if m.get("kind") == "text" and not m.get("sub")]
            if last:
                a.last_text = last[-1].get("text", "")

    async def _send(self, a: Agent, msg: dict) -> bool:
        w = a.writer
        if w is None:
            return False
        try:
            w.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            await w.drain()
            return True
        except Exception:
            return False

    async def _on_runner(self, a: Agent, ev: dict):
        kind = ev.get("ev")
        if kind == "hello":
            self._reload_log(a)            # entries written while nobody was listening
            if ev.get("rate_limit"):
                await self._on_runner(a, {"ev": "rate_limit", "info": ev["rate_limit"]})
            lt = ev.get("last_turn")
            if lt and lt.get("n", 0) > a.handled:
                await self._on_result(a, {**lt, "session_id": ev.get("session_id"), "cost": 0})
            if ev.get("activity") and a.status == "running" and ev.get("working"):
                a.activity = ev["activity"]
            self._emit()
        elif kind == "log":
            entry = ev.get("entry") or {}
            a.add(entry)
            if entry.get("kind") == "text" and not entry.get("sub"):
                a.last_text = entry.get("text", "")
            self._emit()
        elif kind == "activity":
            if a.status in ACTIVE:
                a.activity = ev.get("text") or a.activity
                if a.status == "idle":
                    a.status = "running"
            self._emit()
        elif kind == "result":
            await self._on_result(a, ev)
        elif kind == "request":
            asyncio.get_running_loop().create_task(self._answer_request(a, ev))
        elif kind == "rate_limit":
            fn = getattr(self.engine, "on_rate_limit", None)
            if fn:
                try:
                    fn(ev.get("info") or {}, a.name)
                except Exception:
                    traceback.print_exc()
        elif kind == "failed":
            await self._crashed(a, f"session stopped: {ev.get('error', '')}")

    async def _answer_request(self, a: Agent, ev: dict):
        try:
            if ev.get("kind") == "permission":
                res = await self._permission(a, ev.get("name") or "", ev.get("input") or {})
            else:
                tools = self._tools_cache.get(a.id)
                if tools is None:
                    tools = self._tools_cache[a.id] = {t.name: t.handler for t in self._make_tools(a.id)}
                fn = tools.get(ev.get("tool"))
                res = await fn(ev.get("args") or {}) if fn else _err(f"No hub tool {ev.get('tool')!r}.")
        except Exception as e:
            traceback.print_exc()
            res = _err(f"The app failed to answer: {e}") if ev.get("kind") != "permission" else \
                {"allow": False, "message": f"The app failed to answer: {e}"}
        await self._send(a, {"op": "reply", "id": ev.get("id"), "result": res})

    async def _permission(self, a: Agent, name: str, tool_input: dict) -> dict:
        eng = self.engine
        if a.status == "stopped" or a.id not in self.agents:
            return {"allow": False, "message": "This agent was stopped.", "interrupt": True}
        if eng.settings.get("full_access") and name != "AskUserQuestion":
            return {"allow": True}
        r = await eng._can_use_tool(name, tool_input, SimpleNamespace(agent_id=a.name))
        if type(r).__name__ == "PermissionResultAllow":
            return {"allow": True, "updated_input": getattr(r, "updated_input", None)}
        return {"allow": False, "message": getattr(r, "message", "Refused."),
                "interrupt": bool(getattr(r, "interrupt", False))}

    async def _query(self, a: Agent, text: str):
        """Send a user message to the agent's runner, starting (resuming) one if none is running."""
        if a.run_id and a.writer is None and self._runner_alive(a):
            for _ in range(50):                 # just started or reconnecting: wait for the socket
                if a.writer is not None or not self._runner_alive(a):
                    break
                await asyncio.sleep(0.1)
        if a.run_id and a.writer is not None and await self._send(a, {"op": "query", "text": text}):
            return
        if a.run_id:                            # a runner we can't reach: let it go
            await self._close(a)
        self._launch(a, text)

    async def _start(self, a: Agent):
        try:
            async with a.lock:
                if a.status == "stopped":
                    return
                a.log("task", a.task, **{"from": self._name_of(a.parent)})
                a.activity = "Working…"
                self._emit()
                await self._query(a, f"Your task (from {self._name_of(a.parent)}):\n{a.task}")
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
        self._resolve_continue(a)
        if a.status == "running" and sender != USER and a.run_id:
            # 5.5: it's mid-turn. Hold the message and send it as the next turn when this one ends, so
            # the agent can't finish (and report) before it has read it.
            a.inbox.append((text, sender))
            a.log("in", text, **{"from": self._name_of(sender)}, queued=True)
            self._emit()
            return None
        try:
            async with a.lock:
                a.status, a.turn_from, a.ended, a.paused = "running", sender, None, None
                if sender == USER:
                    a.log("user", shown or text)
                    a.activity = "Reading your message…"
                else:
                    a.log("in", text, **{"from": self._name_of(sender)})
                self._emit()
                await self._query(a, text)
        except Exception as e:
            traceback.print_exc()
            return f"Could not reach {a.name}: {e}"
        return None

    async def _on_result(self, a: Agent, ev: dict):
        n = int(ev.get("n") or 0)
        if n and n <= a.handled:
            return
        a.handled = max(a.handled, n)
        if ev.get("session_id"):
            a.session_id = ev["session_id"]
        a.cost += float(ev.get("cost") or 0)
        if not ev.get("is_error"):
            a.retries = 0                  # 8.3: a turn finished: the crash counter starts again
        if a.status not in ACTIVE:
            self._save(a)
            return
        if ev.get("limit"):
            await self._limit_hit(a, ev["limit"])
            return
        if ev.get("is_error") and ev.get("subtype") != "success":
            await self._fail(a, f"stopped: {ev.get('subtype')} {ev.get('result') or ''}".strip())
            return
        out = (ev.get("result") or a.last_text or "").strip() or "(no output)"
        if a.inbox:                        # 5.5: messages arrived during this turn: read them first
            a.result = out
            await self._flush_inbox(a)
            return
        if a.turn_from == USER and a.reported:
            a.log("user_reply", out)       # R4: a reply to the user's direct message
            a.status, a.activity, a.ended = "done", "Replied to you", time.time()
            self._emit()
            asyncio.get_running_loop().create_task(self._close_if_done(a))
            return
        a.result = out
        if ev.get("bg"):                   # its own background sub-agents are still working
            a.status, a.activity = "idle", "Waiting for its sub-agents"
            self._emit()
            return
        await self._turn_done(a)

    async def _limit_hit(self, a: Agent, limit: dict):
        """4.4: a usage-limit stop. The helper pauses (not a failure) and a chat note says so; at the reset
        the engine resumes it (auto_resume_after_limit) or asks "Resume <name>?"."""
        import usage
        limit = dict(limit or {})
        if not limit.get("reset"):
            limit["reset"] = usage.parse_reset(limit.get("text", "")) or \
                (getattr(self.engine, "usage_window", None) and self.engine.usage_window.state.get("reset"))
        limit["since"] = time.time()
        a.status, a.paused = "paused", limit
        a.activity = self.limit_activity(limit)
        a.log("note", f"Paused: usage limit. {limit.get('text', '')}".strip())
        self._emit()
        note = getattr(self.engine, "limit_note", None)
        if note:
            note(a.name, limit, speak=a.notify)

    def limit_activity(self, limit: dict) -> str:
        """8.3: "waiting for limit reset, resumes ~HH:MM" (auto resume on) or "..., then asks"."""
        import usage
        reset = (limit or {}).get("reset")
        if (self.engine.settings or {}).get("auto_resume_after_limit"):
            when = usage.fmt_time(float(reset) + usage.RESUME_DELAY) if reset else "later"
            return f"waiting for limit reset, resumes ~{when}"
        return f"waiting for limit reset ({usage.fmt_time(reset)}), then asks you"

    async def pause_for_reserve(self, a: Agent, info: dict):
        """8.4: hold a working helper until the 5-hour window resets (the user chose "Pause until reset")."""
        import usage
        if a.status != "running":
            return
        a.status, a.paused = "paused", info
        a.activity = f"paused to save usage, resumes ~{usage.fmt_time(float(info['reset']) + usage.RESUME_DELAY)}"
        a.log("note", "Paused to keep the rest of the 5-hour usage for the user; it carries on after the reset")
        self._emit()
        await self._send(a, {"op": "interrupt"})     # its interrupted turn's result is ignored (status paused)

    async def resume_paused(self, a: Agent):
        """4.4: the usage limit has reset: carry on where it stopped."""
        async with a.lock:
            if a.status != "paused":
                return
            reserve = bool((a.paused or {}).get("reserve"))
            a.status, a.paused, a.activity, a.ended = "running", None, "Resuming after the usage limit…", None
            a.log("note", "Resumed after the usage limit reset")
            self._emit()
            if reserve:                               # 8.4
                await self._query(a, "[You were paused to keep the rest of the user's 5-hour usage for them; the "
                                     "limit has reset now. Continue where you left off; when you're done, end with "
                                     "your result as usual.]")
                return
            await self._query(a, "[The usage limit has reset. Continue where you left off; when you're done, "
                                 "end with your result as usual.]")

    async def _runner_gone(self, a: Agent, run_id: str):
        """The runner exited while the app was up: a result it left behind is handled; a crash mid-turn
        is a failure."""
        st = _read_json(self._adir(a) / "runner.json") or {}
        if st.get("run_id") != run_id:
            st = {}
        lt = st.get("last_turn")
        if lt and lt.get("n", 0) > a.handled:
            await self._on_result(a, {**lt, "session_id": st.get("session_id"), "cost": 0})
        current = a.run_id == run_id
        if current:
            a.run_id, a.proc, a.writer = None, None, None
        if current and a.status == "running" and st.get("phase") not in ("exited", "stopped"):
            why = st.get("error") or "its process stopped unexpectedly"
            await self._crashed(a, f"session stopped: {why}", st.get("session_id"))
        self._save(a)

    async def _crashed(self, a: Agent, why: str, session_id: str | None = None):
        """8.3: the CLI process died mid-turn: resume the same session (up to MAX_RETRIES in a row), like
        the old builder supervisor; after that it's a failure."""
        if a.status not in ("running", "idle") or a.retries >= MAX_RETRIES:
            await self._fail(a, why + (f" (after {a.retries} retries)" if a.retries else ""))
            return
        if not session_id and a.run_id:
            session_id = (self._runner_state(a) or {}).get("session_id")
        a.session_id = a.session_id or session_id
        if a.run_id:                       # let the dead run go now, so its exit isn't counted twice
            a.run_id, a.writer, a.proc = None, None, None
        a.retries += 1
        n = a.retries
        a.status, a.activity = "running", f"Restarting after a crash ({n}/{MAX_RETRIES})…"
        a.log("note", f"{why}. Restarting it (retry {n} of {MAX_RETRIES}).")
        self._emit()

        async def again():
            await asyncio.sleep(min(30, 5 * n))
            async with a.lock:
                if a.status != "running" or a.retries != n:
                    return
                await self._close(a)
                if a.session_id:
                    await self._query(a, RETRY_PROMPT.format(n=n, max=MAX_RETRIES))
                else:
                    await self._query(a, f"Your task (from {self._name_of(a.parent)}):\n{a.task}")
        asyncio.get_running_loop().create_task(again())

    async def _flush_inbox(self, a: Agent):
        """5.5: send the messages that arrived while the agent was mid-turn as its next turn."""
        items, a.inbox = a.inbox, []
        async with a.lock:
            a.status, a.ended = "running", None
            a.turn_from = items[0][1]
            a.activity = "Reading new messages…"
            self._emit()
            await self._query(a, "\n\n".join(t for t, _ in items))

    async def _turn_done(self, a: Agent):
        # 5.5: a parent isn't done while any of its helpers is unfinished (paused or interrupted ones
        # will carry on later); their results wake it for another turn. Stopped children don't count.
        pending = [c for c in self._children(a.id) if c.status in ACTIVE + ("paused", "interrupted")]
        if pending:
            names = ", ".join(c.name for c in pending)
            a.status, a.activity = "idle", f"Waiting for {names}"
            self._emit()
            return
        a.status = "done"
        a.activity = "Finished"
        a.ended = time.time()
        a.log("result", a.result)
        child = self.agents.get(a.turn_from)
        from_child = child is not None and child.parent == a.id
        if not a.reported or a.turn_from == a.parent:
            a.reported = True
            await self._report(a, f"[agent {a.name} finished] {a.result[:RESULT_CHARS]}")
        elif from_child:                    # woken again by a helper after it had reported: send the update
            await self._report(a, f"[agent {a.name} finished (updated result)] {a.result[:RESULT_CHARS]}")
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
            self._to_root(a.chat_id, f"{head}{hint}] {rest}", notify=a.notify)
        elif a.parent in self.agents:
            parent = self.agents[a.parent]
            asyncio.get_running_loop().create_task(self._deliver(parent, text, a.id))

    async def _close_if_done(self, a: Agent):
        """A finished helper's runner exits to free its process; a later message resumes the session."""
        await asyncio.sleep(1)
        async with a.lock:
            if a.status == "done":
                await self._close(a)

    async def _close(self, a: Agent, stop: bool = False):
        """Let the runner go: "exit" (finished) or "stop" (interrupt first). Waits up to 5 s."""
        run_id, link = a.run_id, a.link
        st = self._runner_state(a) if run_id else None
        proc = a.proc
        a.run_id, a.link = None, None
        if link and link is not asyncio.current_task():
            link.cancel()
        if not run_id:
            return
        sent = await self._send(a, {"op": "stop" if stop else "exit"})
        if a.writer:
            try:
                a.writer.close()
            except Exception:
                pass
            a.writer = None
        pid = (st or {}).get("pid") or (proc.pid if proc else None)

        def alive():
            if proc is not None:
                return proc.poll() is None
            return bool(pid) and _is_runner(pid, self._adir(a))
        if not sent and stop and pid and alive():
            try:
                os.killpg(int(pid), signal.SIGTERM)
            except OSError:
                pass
        for _ in range(50):
            if not alive():
                break
            await asyncio.sleep(0.1)
        if alive() and stop and pid:
            try:
                os.killpg(int(pid), signal.SIGKILL)
            except OSError:
                pass
        a.proc = None
        self._save(a)

    async def _fail(self, a: Agent, why: str):
        if a.status in ("stopped", "error"):
            return
        a.status, a.activity, a.ended = "error", why[:160], time.time()
        a.inbox = []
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
        was_active = a.status in ACTIVE + ("paused", "interrupted")
        a.inbox = []
        a.status, a.activity, a.ended, a.paused = "stopped", f"Stopped by {by}", time.time(), None
        a.log("stopped", f"Stopped by {by}")
        self._resolve_continue(a)
        self._emit()
        await self._close(a, stop=True)
        if was_active and by == "the user" and a.parent == ROOT:
            self._to_root(a.chat_id, f"[agent {a.name} was stopped by the user - background update, "
                                     f"stay silent]")

    # ------------------------------------------------------------ 4.3: restart

    async def restore(self):
        """At app start: load the saved tree, reattach to runners that are still running, handle results
        that arrived while the app was down, and ask about helpers that were interrupted."""
        if not self.root.is_dir():
            return
        loaded = []
        for d in self.root.iterdir():
            meta = _read_json(d / "agent.json")
            m = re.fullmatch(r"a(\d+)", d.name)
            if m:
                self.counter = max(self.counter, int(m.group(1)))
            if not meta or meta.get("archived") or meta.get("id") != d.name:
                continue
            a = Agent(meta["id"], meta.get("name") or d.name, meta.get("parent") or ROOT,
                      int(meta.get("depth") or 1), meta.get("task") or "", meta.get("why") or "")
            for k in Agent.META:
                if k in meta:
                    setattr(a, k, meta[k])
            self._attach_sink(a)
            self._reload_log(a)
            self._saved[a.id] = json.dumps(a.meta(), indent=1)
            loaded.append(a)
        if not loaded:
            return
        for a in loaded:
            self.agents[a.id] = a
        print(f"restoring {len(loaded)} helper agent(s)", flush=True)
        interrupted = []
        for a in sorted(loaded, key=lambda x: -x.depth):        # children first
            if a.status == "waiting_approval":
                a.status, a.activity, a.ended = "stopped", "Cancelled: the app closed before it was approved", time.time()
                continue
            st = self._runner_state(a) if a.run_id else None
            if a.run_id and st and self._runner_alive(a, st):
                a.link = asyncio.get_running_loop().create_task(self._link(a, a.run_id))   # reattach
                continue
            lt = (st or {}).get("last_turn")
            if a.run_id and lt and lt.get("n", 0) > a.handled:
                a.run_id = None                     # it finished (or paused) while the app was down
                await self._on_result(a, {**lt, "session_id": (st or {}).get("session_id"), "cost": 0})
                continue
            phase = (st or {}).get("phase")
            if a.status == "running" or (a.run_id and phase in ("working", "starting")):
                interrupted.append(a)
            a.run_id = None
        for a in interrupted:
            a.status, a.activity = "interrupted", "Interrupted while the app was closed"
            a.log("note", "Interrupted: its process stopped while the app was closed")
        self._emit()
        for a in interrupted:
            asyncio.get_running_loop().create_task(self._ask_continue(a))
        resume = getattr(self.engine, "on_agents_restored", None)
        if resume:
            resume([a for a in self.agents.values() if a.status == "paused"])

    def _resolve_continue(self, a: Agent):
        pid, a.prompt_id = a.prompt_id, None
        if pid:
            try:
                self.engine._resolve_prompt(pid, None)
            except Exception:
                pass

    async def _ask_continue(self, a: Agent):
        pid = uuid.uuid4().hex[:8]
        a.prompt_id = pid
        ok = await self._prompt(a, {
            "kind": "confirm", "tool": "continue_agent", "id": pid, "agent": a.name,
            "title": f"{a.name} was interrupted",
            "detail": f"{a.name} was interrupted. Continue from where it left off?\n\nTask: {a.task[:300]}",
            "yes": "Continue", "no": "Discard", "timeout": 6 * 3600})
        if a.prompt_id == pid:
            a.prompt_id = None
        if a.status != "interrupted" or a.id not in self.agents:
            return
        if ok is True:
            async with a.lock:
                a.status, a.activity, a.ended = "running", "Continuing…", None
                a.turn_from = a.parent
                a.log("note", "Continuing from where it left off")
                self._emit()
                if a.session_id:
                    await self._query(a, CONTINUE_PROMPT)
                else:
                    await self._query(a, f"Your task (from {self._name_of(a.parent)}):\n{a.task}")
        elif ok is False:
            a.status, a.activity, a.ended = "stopped", "Discarded after the app restarted", time.time()
            a.log("stopped", "Discarded after the app restarted")
            self._emit()
            if a.parent == ROOT:
                self._to_root(a.chat_id, f"[agent {a.name} was interrupted when the app closed and the "
                                         f"user discarded it - background update, stay silent]")
            elif a.parent in self.agents:
                asyncio.get_running_loop().create_task(self._report(a, f"[agent {a.name} failed] it was "
                                                                    f"interrupted and the user discarded it"))
