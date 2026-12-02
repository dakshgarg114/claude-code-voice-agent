"""4.3: one helper agent, running detached from the app.

  <python> app/agent_runner.py <agent_dir>

The app (orchestrator.AgentHub) starts this in its own process session (start_new_session), so the
helper keeps working when the app quits or crashes. Everything lives in <agent_dir>
(<data dir>/agents/<id>/):

  spec.json     written by the app: options (cwd, model, prompt, tools, hub tool specs, token...)
  runner.json   written here: pid, port, phase, session id, cost, the last turn's result
  log.jsonl     the transcript (one JSON object per line), appended here and by the app
  runner.log    this process's stdout/stderr

The app talks to it over a local TCP socket (127.0.0.1, random port in runner.json, a token from
spec.json), newline-delimited JSON:
  app -> runner  {"op": "hello", "token"} {"op": "query", "text"} {"op": "interrupt"} {"op": "stop"}
                 {"op": "exit"} {"op": "reply", "id", "result"}
  runner -> app  {"ev": "hello", ...} {"ev": "log", "entry"} {"ev": "activity", "text"}
                 {"ev": "result", "n", "result", "is_error", "subtype", "session_id", "cost", "limit", "bg"}
                 {"ev": "request", "id", "kind": "permission" | "hub", ...} {"ev": "rate_limit", "info"}

Permission checks and hub tools (spawn_agent, message_agent...) are requests to the app. If the app
isn't connected, the runner waits a little for it to come back, then falls back: safe tools are
allowed, anything else is refused with a message that the app is closed.

The runner exits when the app says so (a finished helper's session is closed; a later message
resumes it in a new runner), when stopped, or after IDLE_EXIT seconds idle with no app connected.
"""

import asyncio
import json
import os
import re
import sys
import time
import traceback
import uuid
from pathlib import Path

IDLE_EXIT = float(os.environ.get("CVA_RUNNER_IDLE_EXIT", "120"))
WAIT_APP = float(os.environ.get("CVA_RUNNER_WAIT_APP", "20"))
SUB_TOOLS = ("Task", "Agent")
MAX_BUFFER = 32 * 1024 * 1024        # 8.6 (same as voice_agent.MAX_BUFFER; this file runs on its own)
TERMINAL = ("completed", "failed", "killed", "stopped", "error", "cancelled")

LIMIT_RE = re.compile(r"(hit your|reached your|usage limit|\blimit reached)", re.I)


def write_json(path: Path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


def append_log(path: Path, entry: dict):
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:     # one write per line (O_APPEND): no interleaving
        f.write(line)


def tool_label(name: str, inp: dict) -> str:
    try:
        from labels import tool_label as _tl
        return _tl(name, inp)
    except Exception:
        return name


class Runner:
    def __init__(self, adir: Path):
        self.dir = adir
        self.spec = json.loads((adir / "spec.json").read_text())
        self.token = self.spec["token"]
        self.state_file = adir / "runner.json"
        self.log_file = adir / "log.jsonl"
        self.state = {"run_id": self.spec.get("run_id"), "pid": os.getpid(), "port": None, "phase": "starting", "started": time.time(),
                      "session_id": self.spec.get("resume"), "cost": 0.0, "turn": 0, "last_turn": None,
                      "activity": "Starting…", "rate_limit": None, "updated": time.time()}
        self.client = None
        self.writer = None              # the app's connection (one at a time)
        self.connected = asyncio.Event()
        self.pending: dict[str, dict] = {}   # request id -> {"msg", "future"}
        self.exit = asyncio.Event()
        self.last_text = ""
        self.limit = None               # usage-limit info seen during this turn
        self.rate_limit = None          # the latest RateLimitEvent info
        self.subs: dict[str, str] = {}  # Task/Agent tool_use_id -> description (internal sub-agents)
        self.bg: set = set()            # background task ids still running
        self.idle_since = None
        self.working = False
        self.last_cost = 0.0

    # ------------------------------------------------------------ state + transcript

    def save(self, **changes):
        self.state.update(changes, updated=time.time())
        write_json(self.state_file, self.state)

    def send(self, msg: dict):
        w = self.writer
        if w is None:
            return False
        try:
            w.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            return True
        except Exception:
            return False

    def log(self, kind: str, text: str, **extra):
        entry = {"u": uuid.uuid4().hex[:12], "t": time.time(), "kind": kind, "text": str(text)[:2000],
                 "src": "runner", **extra}
        append_log(self.log_file, entry)
        self.send({"ev": "log", "entry": entry})

    def activity(self, text: str):
        self.state["activity"] = text[:160]
        self.send({"ev": "activity", "text": self.state["activity"]})

    # ------------------------------------------------------------ requests to the app

    async def request(self, kind: str, payload: dict):
        """Ask the app (permission / hub tool). None if the app isn't there (after WAIT_APP)."""
        rid = uuid.uuid4().hex[:10]
        msg = {"ev": "request", "id": rid, "kind": kind, **payload}
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = {"msg": msg, "future": fut}
        try:
            while True:
                if not self.connected.is_set():
                    try:
                        await asyncio.wait_for(self.connected.wait(), WAIT_APP)
                    except asyncio.TimeoutError:
                        return None
                self.send(msg)
                lost = asyncio.ensure_future(self._lost())
                done, _ = await asyncio.wait({fut, lost}, return_when=asyncio.FIRST_COMPLETED)
                lost.cancel()
                if fut in done:
                    return fut.result()
                # the app went away mid-request: wait for it to come back and ask again
        finally:
            self.pending.pop(rid, None)

    async def _lost(self):
        while self.connected.is_set():
            await asyncio.sleep(0.2)

    async def can_use_tool(self, name, tool_input, _ctx):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if name.startswith("mcp__hub__"):
            return PermissionResultAllow()
        if self.spec.get("full_access") and name != "AskUserQuestion":
            return PermissionResultAllow()
        r = await self.request("permission", {"name": name, "input": tool_input})
        if r is None:
            if name in set(self.spec.get("safe_tools") or []):
                return PermissionResultAllow()
            return PermissionResultDeny(message=f"The voice app is closed right now, so nobody can approve "
                                        f"{name}. Carry on without it, or stop and say so in your result.")
        if r.get("allow"):
            upd = r.get("updated_input")
            return PermissionResultAllow(updated_input=upd) if upd else PermissionResultAllow()
        return PermissionResultDeny(message=r.get("message") or "Refused.", interrupt=bool(r.get("interrupt")))

    def hub_tools(self):
        from claude_agent_sdk import tool

        tools = []
        for spec in self.spec.get("hub_tools") or []:
            name = spec["name"]

            async def handler(args, _name=name):
                r = await self.request("hub", {"tool": _name, "args": args})
                if r is None:
                    return {"content": [{"type": "text", "text": "The voice app is closed right now, so hub "
                                         "tools don't work. Carry on without them."}], "is_error": True}
                return r
            tools.append(tool(name, spec.get("description", ""), spec.get("schema") or {})(handler))
        return tools

    # ------------------------------------------------------------ the Claude session

    def options(self):
        from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server

        sp = self.spec
        extra = {"tools": sp["tools"]} if sp.get("tools") else {}
        return ClaudeAgentOptions(
            **extra,
            cwd=sp["cwd"],
            model=sp.get("model"),
            system_prompt={"type": "preset", "preset": "claude_code", "append": sp.get("append", "")},
            mcp_servers={"hub": create_sdk_mcp_server("hub", tools=self.hub_tools())},
            strict_mcp_config=True,          # no kokoro-tts: helpers never speak
            setting_sources=["user", "project", "local"],
            allowed_tools=[],
            can_use_tool=self.can_use_tool,
            env={"ENABLE_TOOL_SEARCH": "false", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"},   # 8.2: no claude.ai connectors
            resume=self.state.get("session_id"),
            max_buffer_size=MAX_BUFFER,      # 8.6: images and big tool results (the SDK default is 1 MB)
            permission_mode="bypassPermissions" if sp.get("full_access") else None,
        )

    async def connect_claude(self):
        if self.spec.get("fake"):        # tests: a scripted stand-in for Claude (tests/fake_claude.py)
            sys.path.insert(0, self.spec["fake"])
            from fake_claude import FakeClient
            self.client = FakeClient(self.options(), runner=self)
        else:
            from claude_agent_sdk import ClaudeSDKClient
            self.client = ClaudeSDKClient(options=self.options())
        await self.client.connect()
        asyncio.get_running_loop().create_task(self.read())

    async def query(self, text: str):
        self.working, self.idle_since, self.limit = True, None, None
        self.save(phase="working")
        await self.client.query(text)

    async def read(self):
        try:
            async for msg in self.client.receive_messages():
                try:
                    self.on_message(msg)
                except Exception:
                    traceback.print_exc()
        except Exception as e:
            traceback.print_exc()
            self.save(phase="failed", error=str(e)[:300])
            self.send({"ev": "failed", "error": str(e)[:300]})
            self.exit.set()

    def _limit_from(self, text: str):
        info = self.rate_limit or {}
        return {"text": text.strip()[:300], "reset": info.get("resets_at"), "type": info.get("rate_limit_type")}

    def on_message(self, msg):
        from claude_agent_sdk import (AssistantMessage, RateLimitEvent, ResultMessage, SystemMessage,
                                      TextBlock, ToolResultBlock, ToolUseBlock, UserMessage)

        if isinstance(msg, RateLimitEvent):
            i = msg.rate_limit_info
            self.rate_limit = {"status": i.status, "resets_at": i.resets_at, "rate_limit_type": i.rate_limit_type,
                               "utilization": i.utilization, "t": time.time()}
            self.save(rate_limit=self.rate_limit)
            self.send({"ev": "rate_limit", "info": self.rate_limit})
            return
        if isinstance(msg, ResultMessage):
            self.on_result(msg)
            return
        if isinstance(msg, SystemMessage):
            self.on_system(msg)
            return
        if isinstance(msg, UserMessage):
            if isinstance(msg.content, list):
                for b in msg.content:
                    if isinstance(b, ToolResultBlock) and b.tool_use_id in self.subs:
                        text = b.content if isinstance(b.content, str) else " ".join(
                            str(x.get("text", "")) for x in (b.content or []) if isinstance(x, dict))
                        if not re.search(r"(running in the background|async_launched|agentId)", text or "", re.I) \
                                or b.is_error:
                            self.log("sub_done", (text or "")[:1500], sub=b.tool_use_id,
                                     status="failed" if b.is_error else "completed")
            return
        if not isinstance(msg, AssistantMessage):
            return
        sub = getattr(msg, "parent_tool_use_id", None)
        if self.working is False and not sub:   # Claude started on its own (a background task finished)
            self.working, self.idle_since = True, None
            self.save(phase="working")
        err = getattr(msg, "error", None)
        for block in msg.content:
            if isinstance(block, ToolUseBlock):
                label = tool_label(block.name, block.input or {})
                if sub:
                    self.activity(f"Subagent: {label}")
                    self.log("tool", label, sub=sub, detail=_detail(block.input))
                    continue
                self.activity(label)
                extra = {}
                if block.name in SUB_TOOLS:
                    desc = (block.input or {}).get("description") or (block.input or {}).get("subagent_type") \
                        or "sub-agent"
                    self.subs[block.id] = desc
                    extra = {"sub_start": block.id, "subagent_type": (block.input or {}).get("subagent_type"),
                             "prompt": str((block.input or {}).get("prompt", ""))[:1500]}
                self.log("tool", label, detail=_detail(block.input), **extra)
            elif isinstance(block, TextBlock) and block.text.strip():
                text = block.text.strip()
                if (err == "rate_limit" or (msg.model == "<synthetic>" and LIMIT_RE.search(text))) and not sub:
                    self.limit = self._limit_from(text)
                if sub:
                    self.log("text", text, sub=sub)
                    continue
                self.last_text = text
                self.activity(text.splitlines()[0])
                self.log("text", text)

    def on_system(self, msg):
        data = getattr(msg, "data", None) or {}
        st = msg.subtype
        if st == "init" and data.get("session_id") and data["session_id"] != self.state.get("session_id"):
            self.save(session_id=data["session_id"])    # 8.3: known before the first result (crash retry)
        if st == "task_started":
            tid = data.get("task_id")
            if tid:
                self.bg.add(tid)
        elif st in ("task_notification", "task_updated"):
            tid = data.get("task_id")
            status = data.get("status") or (data.get("patch") or {}).get("status")
            if tid and status in TERMINAL:
                self.bg.discard(tid)
                tuid = data.get("tool_use_id")
                if tuid and tuid in self.subs:
                    self.log("sub_done", data.get("summary") or status, sub=tuid, status=status)

    def on_result(self, msg):
        sid = msg.session_id or self.state.get("session_id")
        total = float(msg.total_cost_usd or 0)
        delta = total - self.last_cost if total >= self.last_cost else total
        self.last_cost = total
        text = (msg.result or "").strip()
        limit = self.limit
        if not limit and msg.is_error and LIMIT_RE.search(text) and ("limit" in text.lower()):
            limit = self._limit_from(text)
        n = self.state["turn"] + 1
        turn = {"n": n, "result": text or self.last_text, "is_error": bool(msg.is_error),
                "subtype": msg.subtype, "t": time.time(), "limit": limit, "bg": len(self.bg)}
        self.working, self.idle_since, self.limit = False, time.monotonic(), None
        self.save(turn=n, last_turn=turn, session_id=sid, cost=round(self.state["cost"] + max(delta, 0), 6),
                  phase="limit" if limit else "idle")
        self.send({"ev": "result", **turn, "session_id": sid, "cost": max(delta, 0)})

    # ------------------------------------------------------------ the app's connection

    async def on_conn(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            hello = json.loads(line or b"{}")
            if hello.get("op") != "hello" or hello.get("token") != self.token:
                writer.close()
                return
        except Exception:
            writer.close()
            return
        old, self.writer = self.writer, writer
        if old:
            try:
                old.close()
            except Exception:
                pass
        self.connected.set()
        self.send({"ev": "hello", **{k: self.state.get(k) for k in
                                     ("run_id", "pid", "phase", "session_id", "turn", "last_turn", "activity", "rate_limit")},
                   "working": self.working, "bg": len(self.bg)})
        for p in list(self.pending.values()):      # questions asked while the app was away
            self.send(p["msg"])
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    await self.on_command(json.loads(line))
                except Exception:
                    traceback.print_exc()
        except Exception:
            pass
        finally:
            if self.writer is writer:
                self.writer = None
                self.connected.clear()
                if not self.working:
                    self.idle_since = time.monotonic()

    async def on_command(self, cmd: dict):
        op = cmd.get("op")
        if op == "query":
            await self.query(str(cmd.get("text") or ""))
        elif op == "interrupt":
            try:
                await asyncio.wait_for(self.client.interrupt(), 3)
            except Exception:
                pass
        elif op in ("stop", "exit"):
            if op == "stop" and self.working:
                try:
                    await asyncio.wait_for(self.client.interrupt(), 3)
                except Exception:
                    pass
            self.save(phase="stopped" if op == "stop" else "exited")
            self.exit.set()
        elif op == "reply":
            p = self.pending.get(cmd.get("id"))
            if p and not p["future"].done():
                p["future"].set_result(cmd.get("result") or {})

    async def watchdog(self):
        """Exit when idle (turn done, no background tasks) with no app connected for IDLE_EXIT s."""
        while not self.exit.is_set():
            await asyncio.sleep(1)
            if self.working or self.bg or self.connected.is_set() or self.idle_since is None:
                continue
            if time.monotonic() - self.idle_since >= IDLE_EXIT:
                print("idle with no app connected: exiting", flush=True)
                self.save(phase="exited")
                self.exit.set()

    async def main(self):
        server = await asyncio.start_server(self.on_conn, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        self.save(port=port, phase="starting")
        print(f"runner {self.spec.get('id')} pid {os.getpid()} port {port}", flush=True)
        try:
            await self.connect_claude()
            prompt = self.spec.get("prompt")
            if prompt:
                await self.query(prompt)
            else:
                self.idle_since = time.monotonic()
                self.save(phase="idle")
            asyncio.get_running_loop().create_task(self.watchdog())
            await self.exit.wait()
        except Exception as e:
            traceback.print_exc()
            self.save(phase="failed", error=str(e)[:300])
            self.send({"ev": "failed", "error": str(e)[:300]})
        finally:
            await asyncio.sleep(0.1)          # let the last events go out
            if self.state.get("phase") in ("working", "starting", "idle", "limit"):
                self.save(phase="exited")
            server.close()
            try:
                await asyncio.wait_for(self.client.disconnect(), 5)
            except Exception:
                pass


def _detail(inp) -> str:
    inp = inp or {}
    for key in ("command", "file_path", "url", "path", "pattern", "query", "prompt", "description"):
        if inp.get(key):
            return str(inp[key])[:600]
    try:
        return json.dumps(inp)[:600]
    except Exception:
        return ""


def main():
    adir = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    asyncio.run(Runner(adir).main())
    os._exit(0)


if __name__ == "__main__":
    main()
