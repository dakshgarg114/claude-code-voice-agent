"""Round 5 offline checks (no Claude, no mic, no audio, throwaway data dirs).

  .venv/bin/python tests/round5_test.py            # every group
  .venv/bin/python tests/round5_test.py memory     # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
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

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r5-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok, detail: str = ""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def run(coro):
    return asyncio.run(coro)


GROUPS = {}


def group(fn):
    GROUPS[fn.__name__] = fn
    return fn


def app_tools_for(engine):
    import app_tools
    captured = {}
    real = app_tools.create_sdk_mcp_server
    app_tools.create_sdk_mcp_server = lambda name, tools: captured.setdefault("tools", tools)
    try:
        app_tools.build_app_server(engine)
    finally:
        app_tools.create_sdk_mcp_server = real
    return {t.name: t.handler for t in captured["tools"]}


def loop_engine(settings=None):
    """A real Engine with its loop running in a thread, but no models, mic or Claude session."""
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


# ---------------------------------------------------------------- 5.1 memory

class FakeVoice:
    def __init__(self):
        self.calls, self.running, self.last_used, self.mute, self.closed = [], False, 0.0, False, 0

    async def speak(self, text, interrupt=True, wait=False, voice=None, speed=None):
        self.calls.append(("speak", text, interrupt, wait, voice, speed))
        self.running = True
        self.last_used = time.monotonic()
        return f"Speaking {len(text.split())} words with {voice or 'af_heart'} (now)."

    async def call(self, name, args):
        self.calls.append((name, args))
        return "Stopped. Cleared 0 queued item(s)." if name == "stop" else '{"af_heart": "x"}'

    async def warm(self):
        self.running = True

    async def close(self):
        self.running = False
        self.closed += 1


@group
def memory():
    import voice
    import voice_agent as va
    check("5.1 MLX cache limit is set (256 MB) for STT", va.MLX_CACHE_LIMIT_MB == 256)
    src = (ROOT / "voice_agent.py").read_text()
    check("5.1 Transcriber caps the cache and clears it after final transcripts",
          "limit_mlx_cache()" in src and "mx.clear_cache()" in src and "release: bool" in src)
    eng_src = (ROOT / "app" / "engine.py").read_text()
    check("5.1 the final transcript releases the cache",
          "self.stt.transcribe(audio, release=True)" in eng_src)
    tts_src = (ROOT / "tts" / "server.py").read_text()
    check("5.1 TTS server caps MLX's cache and clears it after each job",
          "mx.set_cache_limit(MLX_CACHE_LIMIT_MB" in tts_src and "_clear_mlx_cache()" in tts_src)

    # shared TTS: Claude's kokoro-tts tools forward to engine.voice
    captured = {}
    real = None
    import claude_agent_sdk
    real = claude_agent_sdk.create_sdk_mcp_server
    claude_agent_sdk.create_sdk_mcp_server = lambda name, tools: captured.update(name=name, tools=tools) or {"type": "sdk"}
    try:
        class E:
            def __init__(self):
                self.voice, self.muted = FakeVoice(), False

            def tts_muted(self):
                return self.muted
        e = E()
        voice.build_tts_server(e)
    finally:
        claude_agent_sdk.create_sdk_mcp_server = real
    tools = {t.name: t.handler for t in captured["tools"]}
    check("5.1 in-process kokoro-tts server keeps the tool names", captured["name"] == "kokoro-tts"
          and set(tools) == {"speak", "stop", "list_voices"})
    r = run(tools["speak"]({"text": "hello there", "voice": "bf_emma", "speed": 1.2, "wait": True}))
    check("5.1 speak forwards to the shared server (voice, speed, wait)",
          e.voice.calls[-1] == ("speak", "hello there", False, True, "bf_emma", 1.2), r["content"][0]["text"])
    e.muted, n = True, len(e.voice.calls)
    r = run(tools["speak"]({"text": "one two three"}))
    check("5.1 muted session: speak answers without the server", len(e.voice.calls) == n
          and "3 words" in r["content"][0]["text"])
    e.voice.running = False
    r = run(tools["stop"]({}))
    check("5.1 stop with no server running starts nothing", len(e.voice.calls) == n)

    # engine wiring: one set of state/stop files, kokoro-tts replaced by the in-process server
    from engine import Engine
    eng = Engine(lambda ev: None)
    check("5.1 one shared TTS server: replay and Claude share the state/stop files",
          eng.voice.state_file == eng.state_file and eng.voice.stop_file == eng.stop_file
          and eng.voice.sink_file == eng.sink_file)
    check("5.1 engine serves kokoro-tts in-process", '"kokoro-tts": build_tts_server(self)' in eng_src)
    p = Path(eng.stop_file)
    p.unlink(missing_ok=True)
    eng.stop_speech()
    check("5.1 stop with nothing speaking leaves no stale stop file", not p.exists())


# ---------------------------------------------------------------- 5.2 idle unload

class FakeSTT:
    def __init__(self):
        self.loaded, self.last_used, self.loads, self.unloads = True, time.monotonic(), 0, 0

    def unload(self):
        self.loaded = False
        self.unloads += 1

    def load(self):
        time.sleep(0.2)
        self.loaded = True
        self.loads += 1

    def transcribe(self, audio, release=False):
        assert self.loaded
        self.last_used = time.monotonic()
        return "hello world"


class FakeListener:
    def __init__(self):
        self.vad, self.stream, self.hearing, self.last_frame = object(), None, False, time.monotonic()

    def unload_vad(self):
        if self.stream is not None:
            return False
        self.vad = None
        return True


@group
def unload():
    from engine import DEFAULT_SETTINGS
    check("5.2 setting unload_models_min defaults to 5", DEFAULT_SETTINGS.get("unload_models_min") == 5)

    class SE:
        def __init__(self):
            self.settings = {"mute": False, "allow": [], "cwd": "/tmp", "unload_models_min": 5}
            self.prompts, self.events, self.phone = [], [], None
            self.chat = {"id": "c1", "messages": [], "cwd": "/tmp"}

        def update_settings(self, ch):
            self.settings.update(ch)
            return self.settings

        def emit(self, ev):
            self.events.append(ev)
    se = SE()
    tools = app_tools_for(se)
    run(tools["change_setting"]({"name": "unload voice models after", "value": "10"}))
    check("5.2 change_setting covers it (alias)", se.settings["unload_models_min"] == 10)
    run(tools["change_setting"]({"name": "unload_models_min", "value": "0"}))
    check("5.2 0 = never", se.settings["unload_models_min"] == 0)

    eng, _ = loop_engine({"unload_models_min": 0})
    eng.voice = FakeVoice()
    eng.stt, eng.listener, eng.models_ready = FakeSTT(), FakeListener(), True
    eng.voice.running = True
    eng.stt.last_used = eng.listener.last_frame = eng.voice.last_used = time.monotonic() - 3600
    check("5.2 0 = never unloads", eng.unload_idle_models() == [] and eng.stt.loaded)
    eng.settings["unload_models_min"] = 5
    eng.stt.last_used = time.monotonic()
    out = eng.unload_idle_models()
    check("5.2 only what has been idle long enough unloads", "speech recognition" not in out
          and "voice detection" in out and "text to speech" in out, out)
    eng.listener.vad = object()
    eng.listener.stream = object()          # mic open: the VAD keeps running
    eng.stt.last_used = time.monotonic() - 3600
    eng.listener.hearing = True
    check("5.2 nothing unloads mid-utterance", "speech recognition" not in eng.unload_idle_models())
    eng.listener.hearing = False
    out = eng.unload_idle_models()
    check("5.2 STT unloads after the timeout; VAD stays while the mic is open",
          out == ["speech recognition"] and eng.listener.vad is not None, out)
    check("5.2 snapshot reports the model state", eng.models_info()["stt_loaded"] is False)

    # first utterance after an unload: transcribed after the reload, not dropped
    got = []
    eng.utterance_hook = got.append
    import numpy as np
    eng._on_speech_start()                  # speech begins -> reload starts in the background
    eng._on_utterance(np.zeros(16000, dtype=np.float32))
    check("5.2 first utterance after an unload waits for the reload", got == ["hello world"]
          and eng.stt.loads == 1, got)
    eng.stt.unload()
    eng._partial_audio = (eng.utt_gen + 1, np.zeros(100, dtype=np.float32))
    check("5.2 partials don't block on a reload", eng.stt_ready(wait=False) is False)
    eng.stt_ready(wait=True)

    # TTS wakes when a message is sent (while Claude thinks)
    eng.settings["mute"] = False
    eng.settings["mode"] = "voice"
    eng.voice.running = False
    eng.send_text("hi", via="text")
    time.sleep(0.3)
    check("5.2 sending a message restarts the TTS server", eng.voice.running)
    eng.voice.running = False
    eng.settings["mode"] = "typing"
    eng.send_text("hi", via="text")
    time.sleep(0.3)
    check("5.2 typing mode doesn't start the TTS server", not eng.voice.running)


# ---------------------------------------------------------------- 5.3 noise reduction

@group
def noise():
    import numpy as np
    import denoise
    check("5.3 RNNoise library loads (pyrnnoise wheel, --no-deps)", denoise.available(), denoise.error())
    d = denoise.Denoiser()
    rng = np.random.default_rng(0)
    x = (rng.standard_normal(16000 * 2) * 0.02).astype(np.float32)
    outs = [d.process(x[i:i + 512]) for i in range(0, len(x), 512)]
    y = np.concatenate(outs)
    check("5.3 streaming: output keeps pace with input (within one 10 ms frame)", abs(len(y) - len(x)) <= 160,
          f"{len(x)} in, {len(y)} out")
    red = 20 * np.log10(np.sqrt(np.mean(x[8000:] ** 2)) / max(1e-9, np.sqrt(np.mean(y[8000:] ** 2))))
    check("5.3 white noise is reduced by more than 15 dB", red > 15, f"{red:.1f} dB")
    t = np.arange(16000) / 16000
    tone = (0.3 * np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    check("5.3 delay compensation is exact for whole clips", len(denoise.denoise(tone)) == len(tone)
          and denoise.delay_samples() == 341)
    from engine import DEFAULT_SETTINGS
    check("5.3 Noise reduction is on by default", DEFAULT_SETTINGS.get("noise_reduction") is True)

    class SE:
        def __init__(self):
            self.settings = {"mute": False, "allow": [], "cwd": "/tmp", "noise_reduction": True}
            self.prompts, self.events, self.phone = [], [], None
            self.chat = {"id": "c1", "messages": [], "cwd": "/tmp"}

        def update_settings(self, ch):
            self.settings.update(ch)
            return self.settings

        def emit(self, ev):
            self.events.append(ev)
    se = SE()
    run(app_tools_for(se)["change_setting"]({"name": "noise suppression", "value": "off"}))
    check("5.3 change_setting covers noise_reduction (alias)", se.settings["noise_reduction"] is False)

    # the Listener decides on denoised audio but hands the ORIGINAL audio to speech recognition
    import voice_agent as va
    turns = []
    lis = va.Listener(turns.append, silence_s=0.6, is_speaking=lambda: False, on_speech_start=lambda: None,
                      denoise=True)
    lis.stream = object()
    import threading as th
    th.Thread(target=lis._run, daemon=True).start()
    sys.path.insert(0, str(ROOT / "tests"))
    from memory_soak import load_wav
    clip = load_wav(ROOT / "tests" / "short_pause.wav")
    noisy = (clip + rng.standard_normal(len(clip)).astype(np.float32) * 0.01).astype(np.float32)
    feed = np.concatenate([np.zeros(8000, np.float32), noisy, np.zeros(24000, np.float32)])
    for i in range(0, len(feed), 512):
        lis.frames.put(feed[i:i + 512])
    t0 = time.time()
    while (not lis.frames.empty() or not turns) and time.time() - t0 < 20:
        time.sleep(0.05)
    time.sleep(0.5)
    ok = bool(turns)
    if ok:
        u = turns[0]
        # the utterance must be a contiguous slice of the noisy input (raw samples, not denoised)
        probe = u[2000:2400]
        idx = None
        for k in range(0, len(feed) - 400):
            if feed[k] == probe[0] and np.array_equal(feed[k:k + 400], probe):
                idx = k
                break
        ok = idx is not None
    check("5.3 speech recognition gets the original audio (denoising only steers the VAD)", ok,
          f"{len(turns)} turn(s)")
    check("5.3 Listener with noise reduction reports it active", lis.denoise and lis._denoiser is not None)
    lis.denoise = False
    lis.frames.put(np.zeros(512, np.float32))
    time.sleep(0.2)
    check("5.3 turning it off drops the denoiser", lis._denoiser is None)


# ---------------------------------------------------------------- 5.5 nested agents

class HubEngine:
    def __init__(self, settings=None):
        self.settings = {"max_agent_depth": 3, "max_agents": 6, "auto_approve_helpers": True, **(settings or {})}
        self.chat = {"cwd": str(DATA), "id": "c1"}
        self.prompts, self.events, self.background = [], [], []

    def emit(self, ev):
        self.events.append(ev)

    async def _open_prompt(self, data, chat_id=None):
        self.prompts.append(data)
        return True

    def send_background(self, text, notify=False, chat_id=None):
        self.background.append((text, notify, chat_id))


@group
def nested():
    import orchestrator
    agents_dir = DATA / "agents-nested"

    async def go():
        eng = HubEngine()
        eng.agents_dir = agents_dir
        hub = orchestrator.AgentHub(eng)
        queries = []

        async def fake_query(a, text):
            queries.append((a.name, text))
            a.run_id = a.run_id or "r-" + a.id
        hub._query = fake_query

        async def no_close(a):
            return None
        hub._close_if_done = no_close
        await hub._spawn("root", "coordinator", "coordinate owl and poet", "demo")
        await asyncio.sleep(0.05)
        coord = next(a for a in hub.agents.values() if a.name == "coordinator")
        await hub._spawn(coord.id, "owl", "an owl fact", "facts")
        await hub._spawn(coord.id, "poet", "an owl poem", "poem")
        await asyncio.sleep(0.05)
        owl = next(a for a in hub.agents.values() if a.name == "owl")
        poet = next(a for a in hub.agents.values() if a.name == "poet")
        out = {}
        # the coordinator's first turn ends: it waits for its helpers
        await hub._on_result(coord, {"n": 1, "result": "Started owl and poet."})
        out["idle_while_children_run"] = coord.status == "idle" and "owl" in coord.activity
        # owl finishes -> wakes the coordinator for a turn
        await hub._on_result(owl, {"n": 1, "result": "Owls can turn their heads 270 degrees."})
        await asyncio.sleep(0.05)
        out["owl_wakes_parent"] = coord.status == "running" and any("Owls can turn" in t for n, t in queries
                                                                      if n == "coordinator")
        # poet finishes WHILE the coordinator is mid-turn: held, not sent into the running turn
        nq = len(queries)
        await hub._on_result(poet, {"n": 1, "result": "Silent wings at night / golden eyes so bright"})
        await asyncio.sleep(0.05)
        out["held_mid_turn"] = len(queries) == nq and len(coord.inbox) == 1
        # the coordinator's turn ends with the premature text: not done, poet's result is sent next
        await hub._on_result(coord, {"n": 2, "result": "Got the owl facts. Still waiting on poet."})
        await asyncio.sleep(0.05)
        out["not_done_early"] = coord.status == "running" and not any("coordinator finished" in b[0]
                                                                     for b in eng.background)
        out["poet_result_delivered_next"] = any("Silent wings" in t for n, t in queries[nq:] if n == "coordinator")
        # its next turn ends: now it's done and reports once, with the full result
        await hub._on_result(coord, {"n": 3, "result": "Owl fact: heads turn 270 degrees. Poem: Silent wings at night / golden eyes so bright"})
        reports = [b for b in eng.background if "coordinator finished" in b[0]]
        out["done_once_with_full_result"] = coord.status == "done" and len(reports) == 1 and "Silent wings" in reports[0][0]
        out["done_after_children"] = coord.ended >= max(owl.ended, poet.ended)
        # a paused child also keeps the parent waiting
        await hub._spawn("root", "lead", "lead", "x")
        await asyncio.sleep(0.05)
        lead = next(a for a in hub.agents.values() if a.name == "lead")
        await hub._spawn(lead.id, "sleeper", "s", "x")
        sleeper = next(a for a in hub.agents.values() if a.name == "sleeper")
        sleeper.status = "paused"
        await hub._on_result(lead, {"n": 1, "result": "waiting"})
        out["paused_child_keeps_parent_waiting"] = lead.status == "idle"
        # stopping its children explicitly lets it finish
        await hub._stop(sleeper.id, by="lead")
        lead.status = "running"
        await hub._on_result(lead, {"n": 2, "result": "stopped the sleeper; done"})
        out["stopped_children_dont_block"] = lead.status == "done"
        # names: a running agent's name is refused with a clear message; a finished one's is explicit
        r = await hub._spawn("root", "lead2", "x", "x")
        await asyncio.sleep(0.02)
        l2 = next(a for a in hub.agents.values() if a.name == "lead2")
        r = await hub._spawn("root", "lead2", "again", "x")
        out["running_name_refused"] = r.get("is_error") and "already running" in r["content"][0]["text"]
        l2.status = "done"
        r = await hub._spawn("root", "lead2", "again", "x")
        out["finished_name_renamed_explicitly"] = (not r.get("is_error") and "lead2-2" in r["content"][0]["text"]
                                                   and "was taken" in r["content"][0]["text"])
        # 5.6: spawn_agent takes an optional model; the runner spec uses it; the tree shows it
        r = await hub._spawn("root", "quick", "x", "x", model="Haiku")
        q = next(a for a in hub.agents.values() if a.name == "quick")
        hub.engine.chat = {"cwd": str(DATA), "id": "c1"}
        spec = hub._spec(q, "hi")
        out["model_on_helper"] = q.model == "haiku" and spec["model"] == "claude-haiku-5-5" and \
            next(x for x in hub.tree() if x["id"] == q.id)["model"] == "haiku"
        out["model_in_spawn_schema"] = "model" in next(t for t in hub._make_tools("root") if t.name == "spawn_agent").input_schema["properties"]
        return out
    out = run(go())
    for k, v in out.items():
        check(f"{'5.6' if k.startswith('model') else '5.5'} {k.replace('_', ' ')}", v)


# ---------------------------------------------------------------- 5.7 readable tool activity

@group
def tools():
    import labels
    d = labels.describe
    check("5.7 Terminal uses the command's description", d("Bash", {"command": "ls -la", "description": "List files"})["label"]
          == "Terminal: List files" and d("Bash", {"command": "ls"})["icon"] == "term")
    check("5.7 Read / Edit / Write / search / web labels", d("Read", {"file_path": "/a/b/x.py"})["label"] == "Read file x.py"
          and d("Edit", {"file_path": "/a/y.md"})["label"] == "Edit file y.md" and d("Write", {"file_path": "z"})["group"] == "edit"
          and d("Grep", {"pattern": "foo"})["label"] == "Search files for “foo”"
          and d("WebSearch", {"query": "owls"})["label"] == "Web search: owls"
          and d("WebFetch", {"url": "https://example.com/a"})["label"] == "Open web page example.com")
    check("5.7 app tools in plain words", d("mcp__app__rename_chat", {"title": "Trip"})["label"] == "Rename chat: Trip"
          and d("mcp__app__spawn_agent", {"name": "poet", "model": "haiku"})["label"] == "Start helper 'poet' (haiku)"
          and d("mcp__app__schedule_reminder", {"text": "stretch"})["label"] == "Reminder: stretch")
    check("5.7 other MCP tools as 'server › tool'", d("mcp__github__create_issue", {})["label"] == "Github › create issue"
          and d("mcp__claude_ai_Claude_Docs__batch", {})["label"] == "Claude Docs › batch")
    check("5.7 speak calls are hidden", d("mcp__kokoro-tts__speak", {"text": "hi"}).get("hidden") is True)
    check("5.7 refusals are recognised", labels.is_refusal("Bash is not allowed in voice mode")
          and not labels.is_refusal("file not found"))

    from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage
    eng, events = loop_engine()
    eng.chat["messages"].clear()
    on_loop(eng, eng._begin_turn)
    on_loop(eng, eng._handle, AssistantMessage(content=[ToolUseBlock(id="tu1", name="Bash", input={
        "command": "ls /nope", "description": "List a folder"})], model="m"))
    m = eng.chat["messages"][-1]
    check("5.7 tool line has label, icon, group and input", m["text"] == "Terminal: List a folder" and m["icon"] == "term"
          and m["group"] == "command" and '"ls /nope"' in m["input"] and m["tool_id"] == "tu1")
    on_loop(eng, eng._handle, UserMessage(content=[ToolResultBlock(tool_use_id="tu1", content="ls: /nope: No such file",
                                                                   is_error=True)]))
    check("5.7 its output and error state are attached", m.get("output", "").startswith("ls: /nope") and m["error"] is True
          and any(e.get("type") == "message_update" and e["message"] is m for e in events))
    on_loop(eng, eng._handle, AssistantMessage(content=[ToolUseBlock(id="tu2", name="Write", input={"file_path": "/x"})], model="m"))
    on_loop(eng, eng._handle, UserMessage(content=[ToolResultBlock(tool_use_id="tu2", content="The user doesn't want to proceed with this tool use.", is_error=True)]))
    check("5.7 a refused call is marked refused", eng.chat["messages"][-1].get("refused") is True)
    n = len(eng.chat["messages"])
    on_loop(eng, eng._handle, AssistantMessage(content=[ToolUseBlock(id="tu3", name="mcp__kokoro-tts__speak", input={"text": "hey"})], model="m"))
    check("5.7 a speak call is a spoken line, not a tool line", eng.chat["messages"][-1]["kind"] == "speech" and len(eng.chat["messages"]) == n + 1)


# ---------------------------------------------------------------- 5.9 tools catalogue

@group
def catalog():
    import tools_catalog as tc
    import voice_agent as va
    en = tc.enabled([])
    check("5.9 the explicit set has Grep, Glob, WebFetch (Claude Code's default lacks them)",
          all(t in en for t in ("Grep", "Glob", "WebFetch", "Read", "Bash", "AskUserQuestion")))
    check("5.9 turning a tool off removes it and its tied names", "Bash" not in tc.enabled(["Bash"])
          and "BashOutput" not in tc.enabled(["Bash"]) and "Agent" not in tc.enabled(["Task"]))
    check("5.9 an agent type's list is the base (Grep added to old Glob-only lists)",
          tc.enabled([], ["Read", "Glob"]) == ["Read", "Glob", "Grep"])
    rows = {r["name"]: r for r in tc.overview({"allow": ["Edit"], "disabled_tools": ["WebFetch"]}, va.SAFE_TOOLS)}
    check("5.9 overview: safe tools always allowed, others ask or are allowed, off is off",
          rows["Grep"]["permission"] == "always" and rows["Edit"]["permission"] == "allowed"
          and rows["Bash"]["permission"] == "ask" and rows["WebFetch"]["enabled"] is False and "Agent" not in rows)
    check("5.9 full access shows as such", tc.overview({"full_access": True}, va.SAFE_TOOLS)[0]["permission"] == "full")
    import web_server
    check("5.9 the phone can't change tool permissions", all(k.startswith(web_server.PROTECTED_KEYS)
          for k in ("disabled_tools", "disabled_mcp", "allow", "max_agents", "max_agent_depth"))
          and "set_tool_enabled" not in web_server.ALLOWED)


# ---------------------------------------------------------------- 5.10 fuzzy vocabulary

@group
def vocabulary():
    import vocab
    v = vocab.Vocabulary(DATA / "vocab-r5.json")
    real = {   # real mis-hearings from this project
        "hey cloud code what's in this folder": "hey Claude Code what's in this folder",
        "open plot code please": "open Claude Code please",
        "is data scale running": "is Tailscale running",
        "connect with DD scale": "connect with Tailscale",
        "start C V A": "start CVA",
        "open the c v a app.": "open the CVA app.",
    }
    for heard, want in real.items():
        check(f"5.10 '{heard}' -> '{want}'", v.apply(heard) == want, v.apply(heard))
    near = {   # near-misses that only the fuzzy matcher catches (not in the exact list)
        "use clawed code for this": "use Claude Code for this",
        "check claud code": "check Claude Code",
        "the tale scale VPN": "the Tailscale VPN",
        "use tailscale's app": "use Tailscale's app",
    }
    for heard, want in near.items():
        check(f"5.10 near-miss '{heard}' -> '{want}'", v.apply(heard) == want, v.apply(heard))
    safe = ["I love the cloud", "the cat clawed the sofa", "scale the data", "tail the log", "see the code",
            "the plot thickens", "Claude stops when you talk", "run `tailscale serve` now", "edit .claude/agents/x.md",
            "  keep   my  spacing  ", "kaleidoscope", "a CV and a resume"]
    for t in safe:
        check(f"5.10 left alone: {t!r}", v.apply(t) == t, v.apply(t))
    v2 = vocab.Vocabulary(DATA / "vocab-r5b.json")
    v2.add("jira", "JIRA")
    check("5.10 vocabulary targets are known terms too", "JIRA" in v2.terms() and v2.apply("open gyra") == "open gyra"
          and v2.apply("open jirah board") == "open JIRA board", v2.apply("open jirah board"))
    v.fuzzy = False
    check("5.10 setting off: exact replacements only", v.apply("check claud code") == "check claud code"
          and v.apply("cloud code") == "Claude Code")
    check("5.10 Soundex (full code) and Levenshtein", vocab.soundex("clawedcode") == vocab.soundex("claudecode")
          and vocab.soundex("claudestops") != vocab.soundex("claudecode") and vocab.levenshtein("kitten", "sitting") == 3)
    from engine import DEFAULT_SETTINGS
    check("5.10 'Fix near-misses' is on by default", DEFAULT_SETTINGS.get("vocab_fuzzy") is True)


def main():
    want = [a for a in sys.argv[1:] if not a.startswith("-")] or list(GROUPS)
    for name in want:
        try:
            GROUPS[name]()
        except Exception as e:
            traceback.print_exc()
            check(f"{name} crashed", False, str(e))
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    main()
