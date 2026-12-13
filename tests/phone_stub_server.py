"""Phone connectivity harness, server side: the REAL Engine + Api + PhoneServer with a scripted fake
Claude client, fake speech models and a fake voice that streams synthetic audio to the phone sink.
No Claude calls, no mic, no speakers, a throwaway data dir.

  .venv/bin/python tests/phone_stub_server.py --port 8775 --hosts 127.0.0.1,192.168.1.78 [--chat-kb 700]

Used by tests/phone_soak.py (which starts it in its own process). Prints "READY <port>" when it
listens. A debug endpoint on 127.0.0.1:<port+1> returns JSON stats (open /events and /audio/out
streams, the TTS sink target, threads, open files). Every event the engine emits carries "_t" (the
server's time.time()) so the client can measure delivery latency on the same machine.

What the fake Claude does with the message text:
  (default)      a long turn: ~16 events (tool lines with outputs, text blocks) over ~2 s and
                 --tts-seconds of speech streamed to the phone at --tts-speed x real time
  "big"          one 300 KB text block
  "authfail"     the CLI dies with the "login reached its time limit" error, like an expired login
  "quiet"        a short turn without speech
"""

import argparse
import asyncio
import http.server
import json
import os
import resource
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--data"), "") or
            tempfile.mkdtemp(prefix="cva-phone-stub-"))
DATA.mkdir(parents=True, exist_ok=True)
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tts"))

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8775)
ap.add_argument("--hosts", default="127.0.0.1")
ap.add_argument("--token", default="soak-token")
ap.add_argument("--chat-kb", type=int, default=0, help="pre-fill the open chat with about this many KB")
ap.add_argument("--tts-seconds", type=float, default=12.0)
ap.add_argument("--tts-speed", type=float, default=6.0, help="synthesis speed (x real time)")
ap.add_argument("--amplitude", type=float, default=1e-4,
                help="synthetic speech level. Default: inaudible. Only phone_soak.py (a Python client that never "
                     "plays anything) raises it, so clip sizes are realistic; browser tests keep the default")
ap.add_argument("--keepalive", type=float, default=None, help="override the SSE keep-alive interval (s)")
ap.add_argument("--level", action="store_true", help="emit mic-level events ~12/s (listening on the Mac)")
ap.add_argument("--real-voice", action="store_true",
                help="11.1a end-to-end: the real Listener (VAD, smart end of turn) and speech recognition (Parakeet, "
                     "from the local cache); the Mac mic is a FAKE stream of silence that records when it opens/closes")
ap.add_argument("--schedule", action="store_true", help="start with one reminder (for the Schedules panel)")
ap.add_argument("--auto-listen", action="store_true", help="the Mac mic is on at start (with --real-voice)")
ap.add_argument("--data", default=None, help="data dir to use (default: a new temp dir)")
ARGS = ap.parse_args()

import claude_agent_sdk as sdk  # noqa: E402
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock, UserMessage  # noqa: E402
from claude_agent_sdk import ToolResultBlock  # noqa: E402
from claude_agent_sdk._errors import ResultError  # noqa: E402


def _capture_server(name, version="1.0.0", tools=None):
    return {"type": "sdk", "name": name, "tools": {t.name: t.handler for t in (tools or [])}}


sdk.create_sdk_mcp_server = _capture_server
import app_tools  # noqa: E402
app_tools.create_sdk_mcp_server = _capture_server

AUTH_MSG = ("Claude Code returned an error result: Failed to authenticate: this login reached its time limit "
            "and cannot be renewed. Run `claude auth login` to sign in again, or use `claude setup-token` and "
            "set CLAUDE_CODE_OAUTH_TOKEN for unattended jobs")
LOREM = ("The quick brown fox jumps over the lazy dog while the build runs and the tests pass one by one. ")


RECEIVED = []          # images the fake Claude got (11.1a e2e)


class FakeClient:
    def __init__(self, options=None):
        self.options = options
        self.q = asyncio.Queue()
        self.task = None

    async def set_model(self, model=None):
        pass

    async def toggle_mcp_server(self, name, enabled):
        pass

    async def get_mcp_status(self):
        return {"mcpServers": []}

    async def connect(self):
        pass

    async def query(self, text):
        self.images = 0
        if not isinstance(text, str):            # a message with images: an async generator of SDK dicts
            parts = []
            async for m in text:
                for b in (m.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text":
                        parts.append(b.get("text") or "")
                    elif isinstance(b, dict) and b.get("type") == "image":
                        self.images += 1
                        RECEIVED.append({"media_type": (b.get("source") or {}).get("media_type"),
                                         "bytes": len((b.get("source") or {}).get("data") or "") * 3 // 4})
            text = " ".join(parts)
        self.task = asyncio.get_running_loop().create_task(self._respond(text))

    async def _result(self, is_error=False, sub="success"):
        await self.q.put(ResultMessage(subtype=sub, duration_ms=5, duration_api_ms=5, is_error=is_error,
                                       num_turns=1, session_id=f"sess-{id(self)}", total_cost_usd=0.0,
                                       usage={}, result="ok"))

    async def _respond(self, text):
        low = text.lower()
        try:
            if "authfail" in low or "authraw" in low:
                await asyncio.sleep(0.3)
                if "authfail" in low:    # like the real CLI: an error result first, then the exit
                    await self.q.put(ResultMessage(subtype="success", duration_ms=5, duration_api_ms=5, is_error=True,
                                                   num_turns=1, session_id=f"sess-{id(self)}", total_cost_usd=0.0,
                                                   usage={}, result=AUTH_MSG.split(": ", 1)[1]))
                await self.q.put(ResultError(AUTH_MSG, exit_code=1))
                return
            if "ask" in low.split():         # a permission popup the phone has to answer
                r = await self.options.can_use_tool("Bash", {"command": "rm -rf build/tmp"}, SimpleNamespace(agent_id=None))
                await self.q.put(AssistantMessage(content=[TextBlock(text=f"Done: ask -> {type(r).__name__}")], model="fake"))
                await self._result()
                return
            if "code" in low.split():
                await self.q.put(AssistantMessage(content=[TextBlock(text=(
                    "Here is the script:\n\n```python\nimport subprocess, sys\n"
                    "result = subprocess.run(['git', 'log', '--oneline', '--decorate', '--graph', '--all', '-n', '50'], "
                    "capture_output=True, text=True, check=False)  # a long line that must scroll inside its box\n"
                    "print(result.stdout)\n```\n\nRun it with `python3 log.py`. **Done: code**"))], model="fake"))
                await self._result()
                return
            if "big" in low:
                await self.q.put(AssistantMessage(content=[TextBlock(text=(LOREM * 4000)[:300_000])], model="fake"))
                await self._result()
                return
            if self.images:                  # 11.1a e2e: the photo reached the agent
                await self.q.put(AssistantMessage(content=[TextBlock(text=f"Done: I got {self.images} image(s).")],
                                                  model="fake"))
                await self._result()
                return
            if "quiet" not in low:
                speak = self.options.mcp_servers["kokoro-tts"]["tools"]["speak"]
                await speak({"text": "Here is a long spoken answer. " * 6})
            for i in range(6):
                await asyncio.sleep(0.25)
                tid = f"t{i}-{time.time()}"
                await self.q.put(AssistantMessage(content=[ToolUseBlock(id=tid, name="Bash",
                                                                        input={"command": f"ls -la /tmp/{i}"})],
                                                  model="fake"))
                await asyncio.sleep(0.05)
                await self.q.put(UserMessage(content=[ToolResultBlock(tool_use_id=tid, content="file\n" * 200,
                                                                      is_error=False)]))
                await self.q.put(AssistantMessage(content=[TextBlock(text=f"Step {i}: " + LOREM * 8)], model="fake"))
            last = (text.strip().splitlines() or [""])[-1]       # (after an app note, e.g. a mode switch)
            await self.q.put(AssistantMessage(content=[TextBlock(text=f"Done: {last[:80]}")], model="fake"))
            await self._result()
        except asyncio.CancelledError:
            await self._result(True, "error_during_execution")

    async def receive_messages(self):
        while True:
            item = await self.q.get()
            if isinstance(item, Exception):
                raise item
            yield item

    async def interrupt(self):
        if self.task and not self.task.done():
            self.task.cancel()

    async def disconnect(self):
        pass

    async def get_context_usage(self):
        return {}

    async def get_server_info(self):
        return {"commands": [], "models": []}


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


REMOTE_AUDIO = [0]     # samples of phone mic audio that reached the speech path (voice chat)


class FakeListener:
    def __init__(self, *a, **k):
        import queue
        self.vad, self.stream, self.hearing, self.last_frame = object(), None, False, time.monotonic()
        self.frames = queue.Queue()
        self._thread = None
        self.level = 0.0

    def _run(self):
        while True:
            REMOTE_AUDIO[0] += len(self.frames.get())

    def start(self):
        pass

    def stop(self):
        pass

    def unload_vad(self):
        return False


MAC_MIC = {"open": False, "opens": 0, "closes": 0, "log": []}


class FakeMacMic:
    """11.1a e2e: stands in for the Mac's microphone (never the real one): feeds silence in real time
    while open and records every open/close, so the test can see the Mac mic pause and resume."""

    def __init__(self, kind, callback):
        self.kind, self.callback, self.run = kind, callback, False
        self.sink_port = None

    def start(self):
        self.run = True
        MAC_MIC.update(open=True, opens=MAC_MIC["opens"] + 1)
        MAC_MIC["log"].append(["open", round(time.time(), 2)])
        threading.Thread(target=self._feed, daemon=True).start()

    def _feed(self):
        block = np.zeros((va.FRAME, 1), dtype=np.float32)
        while self.run:
            try:
                self.callback(block, va.FRAME, None, None)
            except Exception:
                pass
            time.sleep(va.FRAME / va.SR)

    def stop(self):
        if self.run:
            self.run = False
            MAC_MIC.update(open=False, closes=MAC_MIC["closes"] + 1)
            MAC_MIC["log"].append(["close", round(time.time(), 2)])

    def close(self):
        self.stop()


if ARGS.real_voice:
    va._default_stream_factory = lambda kind, cb: FakeMacMic(kind, cb)
else:
    va.Transcriber = FakeSTT
    va.Listener = FakeListener


class FakeVoice:
    """Streams a synthetic tone to the phone sink, like the kokoro-tts server's _speak_remote."""

    def __init__(self, sink_file):
        self.running, self.last_used, self.mute = True, 0.0, False
        from remote_sink import RemoteSink
        self.sink = RemoteSink(sink_file)
        self.cancel = threading.Event()

    def _stream(self):
        sr, chunk = 24000, 12000                    # 0.5 s chunks, like Kokoro's shaped chunks
        n = int(ARGS.tts_seconds * sr / chunk)
        t = np.arange(chunk) / sr
        for i in range(n):
            if self.cancel.is_set() or not self.sink.active():
                return
            # inaudible on purpose (1e-4 amplitude): the bytes still flow, nothing can be heard if a
            # test page ever plays it
            a = (ARGS.amplitude * np.sin(2 * np.pi * (220 + 20 * i) * t)
                 * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
            if not self.sink.send(a):
                return
            time.sleep(chunk / sr / ARGS.tts_speed)
        self.sink.end()

    async def speak(self, text, interrupt=True, wait=False, voice=None, speed=None):
        self.cancel.clear()
        threading.Thread(target=self._stream, daemon=True).start()
        return f"Speaking {len(text.split())} words with af_heart (now)."

    async def call(self, name, args):
        return "ok"

    async def warm(self):
        self.running = True

    async def close(self):
        pass

    async def stop(self):
        self.cancel.set()
        self.sink.stop()


def wait_for(cond, timeout=15.0):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


def main():
    ws = DATA / "workspace"
    shutil.copytree(ROOT / "workspace-template", ws, dirs_exist_ok=True)
    (DATA / "settings.json").write_text(json.dumps({
        "cwd": str(ws), "mute": False, "auto_listen": bool(ARGS.auto_listen), "setup_completed": True, "mode": "voice",
        "unload_models_min": 0, "phone_enabled": True, "phone_network": "local", "phone_port": ARGS.port,
        "phone_token": ARGS.token}))
    import main as appmain
    from engine import Engine
    from web_server import PhoneServer

    api = appmain.Api()
    holder = {}

    def emit(ev):
        ph = holder.get("phone")
        if ph is not None:
            ph.broadcast({**ev, "_t": time.time()})

    eng = Engine(emit)
    api._engine = eng
    eng.voice = FakeVoice(eng.sink_file)
    phone = PhoneServer(api, eng)
    if ARGS.keepalive is not None:
        phone.KEEPALIVE = ARGS.keepalive
    hosts = [h for h in ARGS.hosts.split(",") if h]
    phone._wanted_hosts = lambda: hosts
    api._phone = holder["phone"] = phone
    eng.start()
    wait_for(lambda: eng.models_ready, 120 if ARGS.real_voice else 15)
    if ARGS.chat_kb:
        msgs = []
        while sum(len(m["text"]) for m in msgs) < ARGS.chat_kb * 1024:
            msgs.append({"role": "user", "kind": "text", "text": "question " + LOREM, "t": time.time()})
            msgs.append({"role": "assistant", "kind": "text", "text": LOREM * 20, "t": time.time()})
        eng.chat["messages"].extend(msgs)
    if ARGS.schedule and not eng.schedules.items:
        eng.schedules.add("reminder", "Phone e2e reminder: stretch", in_minutes=90, name="stretch")
        eng.schedules_changed()
    if not phone.start(ARGS.port):
        print("FAILED to start", flush=True)
        sys.exit(1)

    if ARGS.level:
        def levels():
            while True:
                emit({"type": "level", "value": 0.1})
                time.sleep(0.08)
        threading.Thread(target=levels, daemon=True).start()

    class Stats(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            sink = None
            try:
                sink = Path(eng.sink_file).read_text().strip()
            except OSError:
                pass
            body = json.dumps({
                "events": len(phone._streams), "audio": int(phone._audio_pages()), "sink": sink,
                "sink_is_phone": bool(sink and phone.sink_port and sink.endswith(f":{phone.sink_port}")),
                "threads": threading.active_count(), "fds": len(os.listdir("/dev/fd")),
                "rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, 1),
                "busy": eng.busy, "messages": len(eng.chat["messages"]),
                "last": [{"role": m.get("role"), "kind": m.get("kind"), "text": (m.get("text") or "")[:200],
                          "via": m.get("via"), "images": len(m.get("images") or [])}
                         for m in eng.chat["messages"][-3:]],
                # 11.1a e2e: the Mac side, read straight from the engine (and its settings file)
                "settings": eng.settings, "settings_file": json.loads((DATA / "settings.json").read_text()),
                "listening": eng.listening, "phone_mic": eng.phone_mic, "mac_mic": MAC_MIC,
                "mic_owner": phone._mic_owner, "hearing": bool(getattr(eng.listener, "hearing", False)),
                "level": round(float(getattr(eng.listener, "level", 0.0)), 4), "state": eng._state, "remote_audio_s": REMOTE_AUDIO[0] / 16000, "received_images": RECEIVED, "chat_id": eng.chat.get("id"),
                "chats": len(eng.list_chats()), "prompts": len(eng.prompts), "phone_running": phone.running(),
                "port": phone.port, "agents": len(eng.hub.agents),
                "schedule_items": [{"id": i.get("id"), "paused": bool(i.get("paused")), "text": i.get("text")}
                                   for i in eng.schedules.items],
            }, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):     # 11.1a e2e: act as the Mac window (settings, its mic button)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/mac/settings":
                out = api.update_settings(body)
                out = {"ok": True, "phone_running": phone.running(), "phone_enabled": out.get("phone_enabled")}
            elif self.path == "/mac/listen":
                out = {"listening": api.set_listening(bool(body.get("on")))}
            else:
                out = {"error": "unknown"}
            data = json.dumps(out, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    dbg = http.server.ThreadingHTTPServer(("127.0.0.1", ARGS.port + 1), Stats)
    threading.Thread(target=dbg.serve_forever, daemon=True).start()
    print(f"READY {ARGS.port} data={DATA}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
