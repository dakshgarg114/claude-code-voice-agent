"""Round 8 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round8_test.py              # every group
  .venv/bin/python tests/round8_test.py context      # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r8-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(DATA / "claude-projects")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:200] if detail else ''}", flush=True)


# ------------------------------------------------------------------ 8.1 Settings > Context

def group_context():
    import engine
    import prompts

    old = 5200          # round 7's append with screen control off (voice rules, vocab, about block, screen note)
    check("8.1 default context is a third of round 7's or less", len(prompts.DEFAULT_CONTEXT) <= old / 3,
          len(prompts.DEFAULT_CONTEXT))
    check("8.1 default helper text is short", len(prompts.DEFAULT_HELPER) < 700, len(prompts.DEFAULT_HELPER))
    low = prompts.DEFAULT_CONTEXT.lower()
    check("8.1 default keeps voice rules, typing rule, never-quit", all(w in low for w in
          ("speak tool", "short", "typing mode", "never quit", "cva")), "")
    check("8.1 default doesn't describe tools or servers", not re.search(r"mcp__|kokoro|connector", low), "")
    st = {**engine.DEFAULT_SETTINGS}
    check("8.1 settings keys exist, empty = default", st["context_prompt"] == "" and st["helper_prompt"] == ""
          and prompts.context_text(st) == prompts.DEFAULT_CONTEXT and prompts.helper_text(st) == prompts.DEFAULT_HELPER)
    fake = SimpleNamespace(settings={**st, "context_prompt": "MY TEXT", "helper_prompt": "MY HELPER"},
                           chat={"cwd": "/tmp/ws8"})
    a = prompts.main_append(fake, typing=False, screen_on=False)
    check("8.1 user's text first, then templated lines", a.startswith("MY TEXT") and "Current mode: voice" in a
          and "/tmp/ws8" in a and "Screen control is off" in a and "Data dir" in a, a[-300:])
    a2 = prompts.main_append(fake, typing=True, screen_on=True)
    check("8.1 typing mode + screen on lines", "Current mode: typing" in a2 and "Screen control is off" not in a2)
    full = prompts.main_append(SimpleNamespace(settings=st, chat={"cwd": "/tmp/ws8"}), False, False)
    check("8.1 whole default append (with templated lines) well under round 7's", len(full) < old / 2, len(full))
    h = prompts.helper_append(fake, "You are helper 'x'.", "# Your role: r\nDo r.")
    check("8.1 helper append: user text, who, role, facts", h.startswith("MY HELPER") and "helper 'x'" in h
          and "Your role" in h and "Data dir" in h, h[:200])
    src = (ROOT / "app" / "engine.py").read_text()
    check("8.1 engine uses prompts.main_append (no more voice/vocab/about/screen blocks)",
          "prompts.main_append" in src and "vocab_prompt(" not in src and "about_block(" not in src
          and "SCREEN_PROMPT" not in src)
    orch = (ROOT / "app" / "orchestrator.py").read_text()
    check("8.1 helpers use prompts.helper_append", "prompts.helper_append" in orch)
    tools = (ROOT / "app" / "app_tools.py").read_text()
    check("8.1 vocabulary + screen guidance moved into tool descriptions",
          "not words that could be meant literally" in tools and "check my screen" in tools.lower())
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("8.1 Context tab: two boxes, token count, save, reset, applies-to-new note",
          'data-stab="context"' in ui and 'id="ctx-main"' in ui and 'id="ctx-helper"' in ui and "tokens" in ui
          and "data-ctx-save" in ui and "data-ctx-reset" in ui and "new chats and new helpers" in ui)
    main_py = (ROOT / "app" / "main.py").read_text()
    web = (ROOT / "app" / "web_server.py").read_text()
    check("8.1 context_info API (desktop + phone)", "def context_info" in main_py and '"context_info"' in web)


# ------------------------------------------------------------------ 8.2 no claude.ai connectors

def group_connectors():
    import engine
    import voice_agent as va

    args = SimpleNamespace(cwd="/tmp", model=None, allow=[], tts_dir=str(va.DEFAULT_TTS_DIR), mute_tts=True)
    opts = va.build_options(args, "/tmp/state.json")
    check("8.2 chats: ENABLE_CLAUDEAI_MCP_SERVERS=false (tool search still off)",
          opts.env.get("ENABLE_CLAUDEAI_MCP_SERVERS") == "false" and opts.env.get("ENABLE_TOOL_SEARCH") == "false", opts.env)
    check("8.2 chats keep the user's own servers (not strict) and setting sources",
          "strict_mcp_config = False" in (ROOT / "app" / "engine.py").read_text()
          and opts.setting_sources == ["user", "project", "local"])
    import agent_runner
    d = Path(tempfile.mkdtemp(prefix="r8-runner-", dir=DATA))
    (d / "spec.json").write_text(json.dumps({"token": "t", "cwd": "/tmp", "id": "a1"}))
    r = agent_runner.Runner.__new__(agent_runner.Runner)
    r.spec, r.state = json.loads((d / "spec.json").read_text()), {"session_id": None}
    o = r.options()
    check("8.2 helpers: ENABLE_CLAUDEAI_MCP_SERVERS=false", o.env.get("ENABLE_CLAUDEAI_MCP_SERVERS") == "false", o.env)
    check("8.2 is_connector", engine.is_connector({"name": "claude.ai Gmail", "scope": "claudeai"})
          and engine.is_connector({"name": "x", "scope": "claude.ai"}) and not engine.is_connector({"name": "kokoro-tts", "scope": "user"}))
    events = []
    fake = SimpleNamespace(emit=events.append, tools_overview=lambda: {}, mcp_status=[])
    engine.Engine._store_mcp(fake, {"mcpServers": [
        {"name": "mine", "scope": "user", "status": "connected", "tools": []},
        {"name": "claude.ai Claude Docs", "scope": "claudeai", "status": "connected", "tools": []}]})
    names = [x["name"] for x in fake.mcp_status]
    check("8.2 Tools tab: connectors never listed, user's own servers are", "mine" in names and "app" in names
          and not any(n.startswith("claude.ai") for n in names), names)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("8.2 Tools tab note", "connectors_note" in ui and "claude.ai connectors are off in CVA"
          in (ROOT / "app" / "engine.py").read_text())


# ------------------------------------------------------------------ 8.3 archive (UI wiring; behaviour is in detached_test.py)

def group_archive():
    js = (ROOT / "app" / "ui" / "agents.js").read_text()
    check("8.3 Agents tab: Archive, Unarchive, Delete (confirm), Archive all finished, Archived filter",
          all(w in js for w in ("archive_agent", "delete_agent", "archive_finished_agents", "confirm(",
                                "Archive all finished", "Archived (", "agentsShown")))
    main_py = (ROOT / "app" / "main.py").read_text()
    check("8.3 API", all(f"def {n}" in main_py for n in ("archive_agent", "archive_finished_agents", "delete_agent")))
    import orchestrator
    import usage
    check("8.3 resume ~3 minutes after the reset, max 3 crash retries, no turn cap",
          usage.RESUME_DELAY == 180 and orchestrator.MAX_RETRIES == 3
          and "max_turns" not in (ROOT / "app" / "agent_runner.py").read_text())
    hub = orchestrator.AgentHub(SimpleNamespace(settings={"auto_resume_after_limit": True}, agents_dir=DATA / "ag"))
    on = hub.limit_activity({"reset": time.time() + 3600})
    hub.engine.settings["auto_resume_after_limit"] = False
    off = hub.limit_activity({"reset": time.time() + 3600})
    check("8.3 status 'waiting for limit reset, resumes ~HH:MM' (or 'then asks you' with auto resume off)",
          on.startswith("waiting for limit reset, resumes ~") and "then asks you" in off, (on, off))


# ------------------------------------------------------------------ 8.4 usage reserve

def loop_engine(settings=None):
    """A real Engine with its loop in a thread, but no models, mic or Claude session (as in round4_test)."""
    import threading
    from engine import Engine
    events = []
    eng = Engine(events.append)
    eng.settings.update({"mute": True, **(settings or {})})
    eng.turns = None

    def runner():
        asyncio.set_event_loop(eng.loop)
        eng.turns = asyncio.Queue()
        eng.client_lock = asyncio.Lock()
        eng.turn_idle = asyncio.Event()
        eng.turn_idle.set()
        eng.loop.run_forever()
    threading.Thread(target=runner, daemon=True).start()
    while eng.turns is None:
        time.sleep(0.01)
    eng.loop_thread = None
    return eng, events


def on_loop(eng, fn, *a):
    async def go():
        r = fn(*a)
        if asyncio.iscoroutine(r):
            r = await r
        return r
    return asyncio.run_coroutine_threadsafe(go(), eng.loop).result(10)


def group_reserve():
    import engine
    import orchestrator
    check("8.4 setting usage_reserve, default 80", engine.DEFAULT_SETTINGS.get("usage_reserve") == 80)
    eng, events = loop_engine({"auto_resume_after_limit": False})
    sent, resumed = [], []

    async def fake_send(a, msg):
        sent.append((a.id, msg))
        return True

    async def fake_resume(a):
        resumed.append(a.id)
        a.status, a.paused = "running", None
    eng.hub._send = fake_send
    eng.hub.resume_paused = fake_resume
    eng.hub._save = lambda *a, **k: None
    a = orchestrator.Agent("a1", "builder", "root", 1, "build", "test")
    a.status = "running"
    eng.hub.agents[a.id] = a
    bg = engine.ChatSession({"id": "bgchat", "title": "Other chat", "messages": [], "cwd": "/tmp"})
    bg.busy, bg.last_query = True, ("keep working on X", "user")
    eng.sessions.append(bg)
    reset = time.time() + 3600
    prompts = lambda: [p["data"] for p in eng.active.prompts.values() if p["data"].get("tool") == "usage_reserve"]

    def rl(u, r=reset):
        on_loop(eng, eng.on_rate_limit, {"status": "allowed", "resets_at": r, "rate_limit_type": "five_hour",
                                         "utilization": u}, "a1")
        time.sleep(0.3)
    rl(0.5)
    check("8.4 below the reserve: no popup", not prompts())
    a.status, bg.busy = "done", False
    rl(0.85)
    check("8.4 over it but nothing working: no popup (and it can still ask later)", not prompts()
          and eng.usage_window.state.get("reserve_asked") != reset)
    a.status, bg.busy = "running", True
    rl(0.85)
    pr = prompts()
    check("8.4 over it while agents work: the popup", len(pr) == 1 and pr[0]["yes"] == "Pause until reset"
          and pr[0]["no"] == "Keep going" and "Agents have used 85% of your 5-hour limit" in pr[0]["detail"], pr)
    notes = [m["text"] for m in eng.active.chat["messages"] if m.get("role") == "app"]
    check("8.4 a chat note (spoken in voice mode) says the same", any("Pause them until the reset" in t for t in notes))
    rl(0.9)
    check("8.4 asks once per window", len(prompts()) == 1)
    on_loop(eng, eng._resolve_prompt, pr[0]["id"], True)
    time.sleep(0.5)
    check("8.4 Pause until reset: helpers paused (reserve) and interrupted", a.status == "paused"
          and a.paused.get("reserve") and ("a1", {"op": "interrupt"}) in sent and "resumes ~" in a.activity, a.activity)
    check("8.4 background chats paused too", bg.orch_paused and bg.orch_paused.get("reserve")
          and bg.orch_paused.get("query") == "keep working on X")
    on_loop(eng, eng._usage_tick, reset + 60)
    check("8.4 nothing resumes before the reset (+3 min)", a.status == "paused" and bg.orch_paused)
    on_loop(eng, eng._usage_tick, reset + engine.USAGE_RESUME_DELAY + 1)
    time.sleep(0.3)
    check("8.4 after the reset they resume by themselves, even with auto resume off", resumed == ["a1"]
          and bg.orch_paused is None and not [p for p in eng.active.prompts.values()
                                              if p["data"].get("tool") == "resume_after_limit"])
    queued = []
    while not bg.turns.empty():
        queued.append(bg.turns.get_nowait())
    check("8.4 the background chat carries on with its query", queued and "keep working on X" in queued[0][0], queued)
    # next window: the popup is ignored -> agents keep going
    reset2 = reset + 5 * 3600
    a.status, bg.busy = "running", True
    rl(0.95, reset2)
    pr = prompts()
    check("8.4 a new window asks again", len(pr) == 1)
    on_loop(eng, eng._resolve_prompt, pr[0]["id"], None)
    time.sleep(0.3)
    check("8.4 ignored: agents keep going (no silent pause)", a.status == "running" and not bg.orch_paused)
    eng.settings["usage_reserve"] = 0
    rl(0.99, reset2 + 5 * 3600)
    check("8.4 off: never asks", not prompts())
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("8.4 Advanced tab setting with Off", 'id="set-reserve"' in ui and '<option value="0">Off</option>' in ui
          and "usage_reserve" in ui)


# ------------------------------------------------------------------ 8.6 big messages

def group_buffer():
    import engine
    import voice_agent as va
    import agent_runner
    args = SimpleNamespace(cwd="/tmp", model=None, allow=[], tts_dir=str(va.DEFAULT_TTS_DIR), mute_tts=True)
    check("8.6 chats: max_buffer_size 32 MB", va.build_options(args, "/tmp/s.json").max_buffer_size == 32 * 2**20)
    r = agent_runner.Runner.__new__(agent_runner.Runner)
    r.spec, r.state = {"token": "t", "cwd": "/tmp", "id": "a1"}, {"session_id": None}
    check("8.6 helpers: max_buffer_size 32 MB", r.options().max_buffer_size == 32 * 2**20)
    eng, _ = loop_engine()
    err = "Failed to decode JSON: JSON message exceeded maximum buffer size of 1048576 bytes"

    class Dying:
        async def receive_messages(self):
            raise RuntimeError(err)
            yield None

        async def disconnect(self):
            pass

    def die():
        c = Dying()
        eng.active.client, eng.active.busy, eng.active.last_query = c, True, ("look at the screenshot", "user")
        asyncio.run_coroutine_threadsafe(eng._in(eng.active, eng._read(c)), eng.loop).result(10)
        time.sleep(0.2)
        out = []
        while not eng.active.turns.empty():
            out.append(eng.active.turns.get_nowait())
        return out
    q = die()
    notes = [m["text"] for m in eng.active.chat["messages"] if m.get("role") == "app"]
    check("8.6 chat: a turn that dies on a big message is resumed (same chat, next turn uses --resume)",
          q and "retry 1 of 3" in q[0][0] and "look at the screenshot" in q[0][0] and q[0][1] == "agent"
          and eng.active.client is None and any("retry 1 of 3" in t for t in notes), q)
    die(), die()
    q = die()
    errs = [m["text"] for m in eng.active.chat["messages"] if m.get("kind") == "error" and m.get("role") == "assistant"]
    check("8.6 chat: after 3 retries it stops with the error", not q and errs and err in errs[-1], (q, errs[-1:]))
    check("8.6 helpers: the same failure goes through the 8.3 crash retry (--resume)",
          "await self._crashed(a, f\"session stopped:" in (ROOT / "app" / "orchestrator.py").read_text())


def group_live_connectors():
    """Not run by default: starts the bundled CLI twice (no prompt, no usage) and compares MCP status."""
    async def run(env):
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        c = ClaudeSDKClient(options=ClaudeAgentOptions(cwd=tempfile.gettempdir(), setting_sources=["user", "project", "local"],
                                                       strict_mcp_config=False, env=env,
                                                       extra_args={"no-session-persistence": None}))
        await c.connect()
        await asyncio.sleep(4)
        st = await c.get_mcp_status()
        await c.disconnect()
        return [(x.get("name"), x.get("scope")) for x in st.get("mcpServers") or []]
    import voice_agent as va
    off = asyncio.run(run(dict(va.CLAUDE_ENV)))
    check("8.2 live: no claudeai-scope servers with CVA's env", not any(s == "claudeai" for _, s in off), off)


GROUPS = {"context": group_context, "connectors": group_connectors, "archive": group_archive, "reserve": group_reserve, "buffer": group_buffer}
LIVE = {"live_connectors": group_live_connectors}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            {**GROUPS, **LIVE}[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
