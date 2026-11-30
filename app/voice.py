"""The app's voice: ONE kokoro-tts server process the app talks to directly.

5.1: this single server is shared by everything that speaks. Replay (item 3: audio is never saved,
it is regenerated from the text) calls it directly, and Claude's `mcp__kokoro-tts__*` tools are an
in-process SDK MCP server (`build_tts_server`) that forwards to it, so there is one Kokoro model in
RAM per app instead of one per Claude session plus one for replay (~680 MB each). The server writes
the engine's state file while it talks (the mic ignores it) and stops when the stop file appears.
5.2: `close()` after the idle timeout frees the model; the next `speak` starts it again.
"""

import asyncio
import contextlib
import os
import time

from paths import TTS_SERVER, python_exe


class AppVoice:
    def __init__(self, state_file: str, stop_file: str, mute: bool = False, python: str | None = None,
                 sink_file: str | None = None, ref_file: str | None = None):
        self.state_file = state_file
        self.ref_file = ref_file       # 6.3: KOKORO_REF_FILE (copy of the played audio for the echo gate)
        self.on_text = None            # 6.3: on_text(text) for every speak (the barge-in transcript check)
        self.stop_file = stop_file
        self.sink_file = sink_file
        self.mute = mute
        self.python = python or python_exe()
        self._session = None
        self._stack = None
        self._lock = None
        self.last_used = 0.0         # time.monotonic() of the last speak (5.2 idle unload)
        self.starts = 0              # how many times the server process was started

    def _get_lock(self):
        if self._lock is None:       # created on the loop that uses it
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def running(self) -> bool:
        return self._session is not None

    async def _ensure(self):
        if self._session:
            return self._session
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = {**os.environ, "KOKORO_STATE_FILE": self.state_file, "KOKORO_STOP_FILE": self.stop_file}
        if self.sink_file:
            env["KOKORO_SINK_FILE"] = self.sink_file   # phone / echo-cancellation sink (items 15, 4.9)
        if self.ref_file:
            env["KOKORO_REF_FILE"] = self.ref_file
        if self.mute:
            env["KOKORO_MUTE"] = "1"
        params = StdioServerParameters(command=self.python, args=[str(TTS_SERVER)], env=env)
        stack = contextlib.AsyncExitStack()
        try:
            quiet = stack.enter_context(open(os.devnull, "w"))
            read, write = await stack.enter_async_context(stdio_client(params, errlog=quiet))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
        except BaseException:
            await stack.aclose()
            raise
        self._stack, self._session = stack, session
        self.starts += 1
        return session

    async def warm(self):
        """Start the server (and so load Kokoro) ahead of the first reply."""
        async with self._get_lock():
            await self._ensure()

    async def call(self, name: str, args: dict) -> str:
        self.last_used = time.monotonic()
        if name == "speak" and self.on_text:
            try:
                self.on_text(str(args.get("text") or ""))
            except Exception:
                pass
        async with self._get_lock():
            session = await self._ensure()
        try:
            r = await session.call_tool(name, args)
        finally:
            self.last_used = time.monotonic()
        return " ".join(getattr(c, "text", "") for c in r.content)

    async def speak(self, text: str, interrupt: bool = True, wait: bool = False,
                    voice: str | None = None, speed: float | None = None) -> str:
        args = {"text": text, "interrupt": interrupt, "wait": wait}
        if voice:
            args["voice"] = voice
        if speed:
            args["speed"] = speed
        return await self.call("speak", args)

    async def stop(self):
        if self._session:
            with contextlib.suppress(Exception):
                await self._session.call_tool("stop", {})

    async def close(self):
        if self._stack:
            stack, self._stack, self._session = self._stack, None, None
            with contextlib.suppress(Exception):
                await stack.aclose()
        with contextlib.suppress(OSError):
            os.remove(self.state_file)       # never leave "speaking" behind


VOICES_FALLBACK = {"af_heart": "US English, female, warm (default)"}


def build_tts_server(engine):
    """5.1: Claude's kokoro-tts tools (same names and arguments as tts/server.py), served in-process
    and forwarded to the app's one shared TTS server (engine.voice). Muted sessions (Speak replies
    off, typing mode) answer like KOKORO_MUTE without starting the server."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    def ok(text):
        return {"content": [{"type": "text", "text": text}]}

    @tool("speak", "Speak text aloud on the user's speakers. Audio starts within a fraction of a second "
          "and streams while the rest is generated. Returns immediately unless wait=true. Args: text "
          "(what to say; markdown is cleaned up, code blocks are skipped), voice (voice id, see "
          "list_voices; default af_heart), speed (0.5-2.0, default 1.0), interrupt (stop whatever is "
          "being said first), wait (block until it has finished playing).",
          {"type": "object", "properties": {
              "text": {"type": "string"}, "voice": {"type": "string"}, "speed": {"type": "number"},
              "interrupt": {"type": "boolean"}, "wait": {"type": "boolean"}},
           "required": ["text"]})
    async def speak(args):
        text = str(args.get("text") or "")
        if hasattr(engine, "is_active") and not engine.is_active():
            # 5.4: a chat in the background never speaks; the text shows in that chat
            return ok(f"Not spoken: this chat is in the background, so the user will read your words in "
                      f"the chat later ({len(text.split())} words).")
        if engine.tts_muted():
            return ok(f"Speaking {len(text.split())} words with {args.get('voice') or 'af_heart'} (now).")
        try:
            return ok(await engine.voice.speak(text, interrupt=bool(args.get("interrupt", False)),
                                               wait=bool(args.get("wait", False)),
                                               voice=args.get("voice"), speed=args.get("speed")))
        except Exception as e:
            return {"content": [{"type": "text", "text": f"TTS failed: {e}"}], "is_error": True}

    @tool("stop", "Stop speaking immediately and clear anything queued.", {})
    async def stop(_args):
        if not engine.voice.running:
            return ok("Stopped. Cleared 0 queued item(s).")
        return ok(await engine.voice.call("stop", {}))

    @tool("list_voices", "List available voice ids and what they sound like.", {})
    async def list_voices(_args):
        if engine.tts_muted() and not engine.voice.running:
            import json
            return ok(json.dumps(VOICES_FALLBACK))
        return ok(await engine.voice.call("list_voices", {}))

    return create_sdk_mcp_server("kokoro-tts", tools=[speak, stop, list_voices])
