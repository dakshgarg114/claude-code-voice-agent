"""5.4 offline: chats keep running in the background. A scripted fake Claude Code client (no cost, no
network), fake speech models (no mic, no audio), throwaway data dir.

    .venv/bin/python tests/chats_test.py

The fake client understands messages like "slow:1.5 hello" (wait 1.5 s, then answer), "ask" (ask
permission for Bash), and always speaks its answer through the kokoro-tts speak tool, so speech
muting for background chats can be checked.
"""

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-chats-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


# ---------------------------------------------------------------- fakes

import claude_agent_sdk as sdk  # noqa: E402
from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock, ToolUseBlock  # noqa: E402

_real_server = sdk.create_sdk_mcp_server


def _capture_server(name, version="1.0.0", tools=None):
    return {"type": "sdk", "name": name, "tools": {t.name: t.handler for t in (tools or [])}}


sdk.create_sdk_mcp_server = _capture_server
import app_tools  # noqa: E402
app_tools.create_sdk_mcp_server = _capture_server


class FakeClient:
    instances = []

    def __init__(self, options=None):
        self.options = options
        self.q = asyncio.Queue()
        self.closed = False
        self.interrupted = 0
        self.queries = []
        self.task = None
        self.ctx_chat = None
        self.models = []
        FakeClient.instances.append(self)

    async def set_model(self, model=None):
        self.models.append(model)

    async def toggle_mcp_server(self, name, enabled):
        self.toggled = getattr(self, "toggled", []) + [(name, enabled)]

    async def get_mcp_status(self):
        return {"mcpServers": [{"name": "kokoro-tts", "status": "connected", "config": {"type": "sdk"}, "tools": [{"name": "speak"}]},
                               {"name": "github", "status": "failed", "scope": "user", "config": {"type": "stdio"},
                                "error": "spawn ENOENT", "tools": []}]}

    async def connect(self):
        self.ctx_chat = ENGINE._cur().id      # the chat whose context the client was created in

    async def query(self, text):
        self.queries.append(text)
        self.task = asyncio.get_running_loop().create_task(self._respond(text))

    async def _respond(self, text):
        try:
            if text.startswith("/compact"):
                await self.q.put(SystemMessage(subtype="compact_boundary", data={"compact_metadata": {
                    "trigger": "manual", "pre_tokens": 35220, "post_tokens": 6559}}))
                await self.q.put(ResultMessage(subtype="success", duration_ms=5, duration_api_ms=5, is_error=False,
                                               num_turns=1, session_id=f"sess-{id(self)}", total_cost_usd=0.0,
                                               usage={}, result=""))
                return
            words = text.split()
            if words and words[0].startswith("slow:"):
                await asyncio.sleep(float(words[0][5:]))
            if "ask" in words:
                tools = self.options.can_use_tool
                r = await tools("Bash", {"command": "ls"}, SimpleNamespace(agent_id=None))
                text = f"{text} permission={type(r).__name__}"
            speak = self.options.mcp_servers["kokoro-tts"]["tools"]["speak"]
            res = await speak({"text": f"answer to {text[-40:]}"})
            spoken = res["content"][0]["text"]
            await self.q.put(AssistantMessage(content=[ToolUseBlock(id="t1", name="mcp__kokoro-tts__speak",
                                                                    input={"text": f"answer to {text[-40:]}"})],
                                              model="fake"))
            await self.q.put(AssistantMessage(content=[TextBlock(text=f"[tool said: {spoken}]")], model="fake"))
            await self.q.put(ResultMessage(subtype="success", duration_ms=5, duration_api_ms=5, is_error=False,
                                           num_turns=1, session_id=f"sess-{id(self)}", total_cost_usd=0.0,
                                           usage={}, result="ok"))
        except asyncio.CancelledError:
            await self.q.put(ResultMessage(subtype="error_during_execution", duration_ms=5, duration_api_ms=5,
                                           is_error=True, num_turns=1, session_id=f"sess-{id(self)}",
                                           total_cost_usd=0.0, usage={}, result="interrupted"))

    async def receive_messages(self):
        while True:
            yield await self.q.get()

    async def interrupt(self):
        self.interrupted += 1
        if self.task and not self.task.done():
            self.task.cancel()

    async def disconnect(self):
        self.closed = True

    async def get_context_usage(self):
        return {}

    async def get_server_info(self):
        return {"commands": [{"name": "compact", "description": "Compact", "argumentHint": "[focus]", "builtin": True},
                             {"name": "my-review", "description": "Review the diff (project)", "argumentHint": ""}],
                "models": [{"value": "default", "displayName": "Default (recommended)", "resolvedModel": "claude-opus-5-5"},
                           {"value": "sonnet", "displayName": "Sonnet 5.5", "resolvedModel": "claude-sonnet-5-5"}]}


sdk.ClaudeSDKClient = FakeClient

import voice_agent as va  # noqa: E402


class FakeSTT:
    loaded = True
    last_used = time.monotonic()

    def transcribe(self, audio, release=False):
        return "hello"

    def unload(self):
        pass

    def load(self):
        pass


class FakeListener:
    def __init__(self, *a, **k):
        self.vad, self.stream, self.hearing, self.last_frame = object(), None, False, time.monotonic()
        self.frames = None
        self._thread = None
        self.level = 0.0

    def start(self):
        pass

    def stop(self):
        pass

    def unload_vad(self):
        return False


va.Transcriber = FakeSTT
va.Listener = FakeListener

ENGINE = None
EVENTS = []


class FakeVoice:
    def __init__(self):
        self.spoken, self.running, self.last_used, self.mute, self.starts = [], False, 0.0, True, 0

    async def speak(self, text, interrupt=True, wait=False, voice=None, speed=None):
        self.spoken.append(text)
        return f"Speaking {len(text.split())} words with af_heart (now)."

    async def call(self, name, args):
        return "ok"

    async def warm(self):
        self.running = True

    async def close(self):
        self.running = False


def wait_for(cond, timeout=10.0):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


def events(kind, **match):
    return [e for e in EVENTS if e.get("type") == kind and all(e.get(k) == v for k, v in match.items())]


def main():
    global ENGINE
    (DATA / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": False, "auto_listen": False, "setup_completed": True, "mode": "voice",
        "max_running_chats": 3, "unload_models_min": 0}))
    from engine import Engine
    ENGINE = eng = Engine(EVENTS.append)
    eng.voice = FakeVoice()
    eng.start()
    wait_for(lambda: eng.models_ready and eng.client is not None)

    # chat A: a slow request; switch away while it works
    a_id = eng.chat["id"]
    eng.send_text("slow:1.5 first question")
    check("A starts working", wait_for(lambda: eng.session_of(a_id).busy, 5))
    b = eng.new_chat()
    b_id = b["id"]
    sa, sb = eng.session_of(a_id), eng.session_of(b_id)
    check("switching keeps A's live session (client not closed, still busy)",
          sa is not None and sa.client is not None and not sa.client.closed and sa.busy)
    check("the chat on screen is B", eng.active is sb and eng.chat["id"] == b_id)
    eng.send_text("quick question in B")
    check("B answers", wait_for(lambda: any(m.get("kind") == "speech" for m in sb.chat["messages"]), 5))
    check("A finishes in the background", wait_for(lambda: not sa.busy, 5))
    spoken_a = [m for m in sa.chat["messages"] if m.get("role") == "assistant"]
    tool_said_a = " ".join(m["text"] for m in spoken_a if m.get("kind") == "text")
    check("background chat A never spoke (speak tool refused to play it)",
          "Not spoken: this chat is in the background" in tool_said_a
          and not any("first question" in t for t in eng.voice.spoken), tool_said_a[:120])
    check("the chat on screen (B) did speak", any("quick question" in t for t in eng.voice.spoken), eng.voice.spoken)
    check("A's replies are counted as unread", sa.unread >= 1, sa.unread)
    check("a toast for A finishing", bool(events("toast", chat_id=a_id)), events("toast", chat_id=a_id)[-1:])
    check("A's turn_done carries its chat id (the UI ignores it for B)", bool(events("turn_done", chat_id=a_id)))
    acts = events("chat_activity", chat_id=a_id)
    check("sidebar activity events for A (busy then idle, status line)",
          any(e["busy"] for e in acts) and acts and not acts[-1]["busy"] and acts[-1]["activity"], acts[-1:])
    rows = {c["id"]: c for c in eng.list_chats()}
    check("list_chats has live info (busy, unread, activity)", rows.get(a_id, {}).get("unread", 0) >= 1
          and "busy" in rows.get(a_id, {}))
    check("A's client was built in A's context, B's in B's", sa.client.ctx_chat == a_id and sb.client.ctx_chat == b_id)

    # a permission popup from a background chat waits on that chat
    eng.send_background("slow:0.3 ask please", notify=True, chat_id=a_id)
    check("A's popup is opened on A (not on screen)", wait_for(lambda: bool(sa.prompts), 5))
    pe = events("prompt")
    check("prompt event tagged with chat A", pe and pe[-1].get("chat_id") == a_id)
    check("the chat on screen has no popup", not sb.prompts and not eng.snapshot()["prompts"])
    check("A shows a waiting badge (prompts=1)", events("chat_activity", chat_id=a_id)[-1]["prompts"] == 1)
    opened = eng.open_chat(a_id)
    check("opening A shows it (unread reset) and hands the UI its popup",
          opened["id"] == a_id and sa.unread == 0 and events("chat")[-1].get("prompts"))
    pid = next(iter(sa.prompts))
    eng.answer_prompt(pid, True)
    check("answering A's popup resumes A", wait_for(lambda: not sa.busy and not sa.prompts, 5))

    # per-chat Stop
    eng.open_chat(b_id)
    sb.chat["messages"]  # noqa
    eng.send_background("slow:5 long job", notify=True, chat_id=a_id)
    wait_for(lambda: sa.busy, 3)
    eng.stop_chat(a_id)
    check("Stop on a background chat interrupts just that chat", wait_for(lambda: not sa.busy, 5)
          and sa.client.interrupted >= 1 and not sb.busy)

    # background helper results are routed to their chat
    n = len(sa.client.queries)
    eng.send_background("[agent x finished - background update] result text", chat_id=a_id)
    check("send_background(chat_id=A) runs on A while B is on screen",
          wait_for(lambda: len(sa.client.queries) > n, 5) and "result text" in sa.client.queries[-1])

    # chats_status tool (what's happening in my other chats?)
    tools = app_tools.build_app_server(eng)[0]["tools"]
    r = asyncio.run_coroutine_threadsafe(tools["chats_status"]({}), eng.loop).result(5)
    txt = r["content"][0]["text"]
    check("chats_status summarises the other chats", sa.chat["title"][:10] in txt, txt[:200])

    # 5.6: model picker, slash commands, compaction notice
    eng.open_chat(b_id)
    wait_for(lambda: eng.cli_info.get("models"), 5)
    check("5.6 the CLI's command and model lists reach the UI", any(c["name"] == "my-review" for c in eng.cli_info["commands"])
          and any(e.get("type") == "cli_info" for e in EVENTS))
    r = eng.set_chat_model("Sonnet")
    check("5.6 the picker switches the live session in place (set_model, no restart)",
          wait_for(lambda: sb.client.models == ["claude-sonnet-5-5"], 5) and not sb.client.closed
          and sb.chat.get("model") == "sonnet" and r["label"] == "Sonnet 5.5", sb.client.models)
    check("5.6 a 'Model: Sonnet 5.5' note in the chat", wait_for(lambda: any(m.get("text") == "Model: Sonnet 5.5"
                                                                       for m in sb.chat["messages"]), 3))
    nq = len(sb.client.queries)
    eng.send_text("/model haiku")
    check("5.6 /model is handled by the app (not sent to Claude)", wait_for(lambda: sb.chat.get("model") == "haiku", 5)
          and len(sb.client.queries) == nq and sb.client.models[-1] == "claude-haiku-5-5")
    eng.send_text("/compact keep the plan")
    check("5.6 /compact goes to Claude Code as-is (no prefixes)", wait_for(lambda: len(sb.client.queries) > nq, 5)
          and sb.client.queries[-1] == "/compact keep the plan", sb.client.queries[-1:])
    check("5.6 compaction shows a notice with the token counts",
          wait_for(lambda: any("compacted" in (m.get("text") or "") and "35.2k" in m["text"] for m in sb.chat["messages"]), 5))
    eng.send_text("/cost")
    check("5.6 /cost is sent as /usage", wait_for(lambda: sb.client.queries[-1] == "/usage", 5), sb.client.queries[-1:])
    tools = app_tools.build_app_server(eng)[0]["tools"]
    r = asyncio.run_coroutine_threadsafe(tools["switch_model"]({"model": "opus"}), eng.loop).result(5)
    check("5.6 voice: switch_model ('switch to Opus')", sb.chat.get("model") == "opus" and "Opus" in r["content"][0]["text"])
    eng.set_chat_model("default")

    # 5.9: the tool set matches Settings > Tools
    opts = sb.client.options
    check("5.9 sessions get an explicit tool set with Grep, Glob and WebFetch", all(t in opts.tools for t in ("Grep", "Glob", "WebFetch", "Bash"))
          and opts.strict_mcp_config is False, opts.tools)
    old_client = sb.client
    eng.set_tool_enabled("Grep", False)
    eng.send_text("after grep off")
    check("5.9 turning Grep off rebuilds the session without it", wait_for(lambda: sb.client is not old_client and sb.client is not None
          and "Grep" not in sb.client.options.tools, 8))
    from claude_agent_sdk import PermissionResultDeny
    r = asyncio.run_coroutine_threadsafe(eng._can_use_tool("Grep", {}, SimpleNamespace(agent_id=None)), eng.loop).result(5)
    check("5.9 a turned-off tool is refused even if asked for", isinstance(r, PermissionResultDeny))
    eng.set_tool_enabled("Grep", True)
    eng.set_tool_enabled("github", False)
    check("5.9 turning an MCP server off toggles it on the live sessions", wait_for(lambda: ("github", False) in getattr(sb.client, "toggled", []), 8)
          and "github" in eng.settings["disabled_mcp"])
    tv = eng.tools_overview()
    gh = next((m for m in tv["mcp"] if m["name"] == "github"), None)
    check("5.9 overview lists built-ins and MCP servers with status", any(t["name"] == "Grep" for t in tv["builtin"])
          and gh and gh["status"] == "off" and gh["enabled"] is False
          and any(m["name"] == "kokoro-tts" and m.get("builtin") for m in tv["mcp"]), [(m["name"], m["status"]) for m in tv["mcp"]])
    eng.set_tool_enabled("github", True)

    # running-chats limit: idle background chats give up their process first
    eng.update_settings({"max_running_chats": 2})
    c = eng.new_chat()
    eng.send_text("quick in C")
    sc = eng.session_of(c["id"])
    wait_for(lambda: sc.client is not None and not sc.busy, 5)
    live = [x for x in eng.sessions if x.client is not None]
    check("at most max_running_chats live sessions (LRU idle one closed)", len(live) <= 2,
          [(x.chat.get("title"), x.client is not None) for x in eng.sessions])
    # the closed chat still works later (its session resumes)
    eng.send_background("slow:0.1 come back", notify=True, chat_id=a_id)
    check("a chat whose process was closed resumes on its next message",
          wait_for(lambda: any("come back" in q for cl in FakeClient.instances for q in cl.queries), 5))

    # running chats resume after a restart
    eng.update_settings({"max_running_chats": 3})
    eng.send_background("slow:30 very long job", notify=True, chat_id=a_id)
    wait_for(lambda: sa.busy, 3)
    eng.shutdown()
    saved = json.loads((DATA / "running_chats.json").read_text())
    check("shutdown records the chats that were working", any(r["chat_id"] == a_id for r in saved["chats"]), saved)
    EVENTS.clear()
    FakeClient.instances.clear()
    ENGINE = eng2 = Engine(EVENTS.append)
    eng2.voice = FakeVoice()
    eng2.start()
    ok = wait_for(lambda: any("app was restarted" in q for cl in FakeClient.instances for q in cl.queries), 10)
    s2 = eng2.session_of(a_id)
    check("after a restart the working chat resumes by itself", ok and s2 is not None and s2 is not eng2.active)
    check("…with a note in that chat", s2 is not None and any("Resumed after the app restarted" in m.get("text", "")
                                                              for m in s2.chat["messages"]))
    check("…and it doesn't speak (not on screen)", wait_for(lambda: not s2.busy, 40)
          and not any("very long job" in t for t in eng2.voice.spoken))
    eng2.shutdown()

    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        os._exit(2)
