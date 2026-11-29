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
