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
import contextvars
import os
import time

from paths import TTS_SERVER, python_exe


class AppVoice:
    """7.2: the stdio client (`stdio_client` + `ClientSession`, both anyio task groups) lives in ONE
    owner task that enters and exits it. Before, the first `speak` entered it inside whatever task
    called it: usually the in-process kokoro-tts tool handler, which mcp runs inside a per-request
    cancel scope. The handler returned with the TTS client's cancel scopes still open, so leaving the
    request scope raised "Attempted to exit a cancel scope that isn't the current tasks's current cancel
    scope" and took the whole SDK MCP server down (the voice died for the rest of the session). Closing
    from another task (idle unload, quit) failed the same way and could leave the process running.
    Now callers only await a shielded future, so cancelling a caller (an interrupt, barge-in, a chat
    switch) never touches the session, and close() asks the owner to exit."""

    def __init__(self, state_file: str, stop_file: str, mute: bool = False, python: str | None = None,
                 sink_file: str | None = None, ref_file: str | None = None, server_script: str | None = None):
        self.state_file = state_file
        self.ref_file = ref_file       # 6.3: KOKORO_REF_FILE (copy of the played audio for the echo gate)
        self.on_text = None            # 6.3: on_text(text) for every speak (the barge-in transcript check)
        self.on_restart = None         # 7.2: on_restart(reason) after the TTS process died and was restarted
        self.stop_file = stop_file
        self.sink_file = sink_file
        self.mute = mute
        self.python = python or python_exe()
        self.server_script = str(server_script or TTS_SERVER)
        self._session = None
        self._owner = None             # the task that owns the stdio client
        self._ready = None             # future: the session, once initialized
        self._closing = None           # event: tells the owner to exit
        self._lock = None
        self.last_used = 0.0         # time.monotonic() of the last speak (5.2 idle unload)
        self.starts = 0              # how many times the server process was started
        self.restarts = 0            # 7.2: restarts after the process died mid-call

    def _get_lock(self):
        if self._lock is None:       # created on the loop that uses it
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def running(self) -> bool:
        return self._session is not None and self._owner is not None and not self._owner.done()

    async def _own(self, ready, closing):
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = {**os.environ, "KOKORO_STATE_FILE": self.state_file, "KOKORO_STOP_FILE": self.stop_file}
        if self.sink_file:
            env["KOKORO_SINK_FILE"] = self.sink_file   # phone / echo-cancellation sink (items 15, 4.9)
        if self.ref_file:
            env["KOKORO_REF_FILE"] = self.ref_file
        if self.mute:
            env["KOKORO_MUTE"] = "1"
        params = StdioServerParameters(command=self.python, args=[self.server_script], env=env)
        session = None
        try:
            async with contextlib.AsyncExitStack() as stack:
                quiet = stack.enter_context(open(os.devnull, "w"))
                read, write = await stack.enter_async_context(stdio_client(params, errlog=quiet))
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                self._session = session
                self.starts += 1
                if not ready.done():
                    ready.set_result(session)
                await closing.wait()
        except asyncio.CancelledError:
            if not ready.done():
                ready.set_exception(RuntimeError("the voice server was stopped while starting"))
            raise
        except BaseException as e:    # failed to start, or the process died (its task group failed)
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError(repr(e)))
            if not isinstance(e, Exception):
                raise
        finally:
            if self._session is session:
                self._session = None

    async def _ensure(self):
        async with self._get_lock():
            if self._owner is None or self._owner.done():
                loop = asyncio.get_running_loop()
                self._ready, self._closing = loop.create_future(), asyncio.Event()
                self._ready.add_done_callback(lambda f: f.cancelled() or f.exception())   # never "unretrieved"
                # a fresh context: the owner must not inherit a chat's contextvars (5.4)
                self._owner = loop.create_task(self._own(self._ready, self._closing), context=contextvars.Context())
            ready = self._ready
        return await asyncio.shield(ready)

    async def warm(self):
        """Start the server (and so load Kokoro) ahead of the first reply."""
        await self._ensure()

    async def call(self, name: str, args: dict) -> str:
        self.last_used = time.monotonic()
        if name == "speak" and self.on_text:
            try:
                self.on_text(str(args.get("text") or ""))
            except Exception:
                pass
        try:
            for attempt in (1, 2):
                session = await self._ensure()
                try:
                    r = await session.call_tool(name, args)
                    break
                except Exception as e:
                    # a tool's own error comes back as a result, so an exception means the process or
                    # the pipe failed: start a new server and retry once (never for stop)
                    if attempt == 2 or name == "stop":
                        raise
                    await self._drop(session)
                    self.restarts += 1
                    if self.on_restart:
                        with contextlib.suppress(Exception):
                            self.on_restart(f"{type(e).__name__}: {e}")
        finally:
            self.last_used = time.monotonic()
        return " ".join(getattr(c, "text", "") for c in r.content)

    async def _drop(self, session):
        """Retire the owner of `session` if it is still the current one (another caller may already have
        started a new server; an owner whose process died on its own has exited already)."""
        if self._session is session:
            await self.close(keep_state=True)

    async def speak(self, text: str, interrupt: bool = True, wait: bool = False,
                    voice: str | None = None, speed: float | None = None) -> str:
        args = {"text": text, "interrupt": interrupt, "wait": wait}
        if voice:
            args["voice"] = voice
        if speed:
            args["speed"] = speed
        return await self.call("speak", args)

    async def stop(self):
        if self.running:
            with contextlib.suppress(Exception):
                await self._session.call_tool("stop", {})

    async def close(self, keep_state: bool = False):
        owner, closing = self._owner, self._closing
        self._owner, self._session = None, None     # a new _ensure() starts a fresh server
        if owner is not None and not owner.done():
            closing.set()
            # asyncio.wait never raises the owner's own outcome, so a CancelledError here is always ours
            done, _ = await asyncio.wait({owner}, timeout=5)
            if not done:
                owner.cancel()
                await asyncio.wait({owner}, timeout=2)
        if not keep_state:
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
            if hasattr(engine, "voice_notice"):
                engine.voice_notice("failed", f"{type(e).__name__}: {e}")   # 7.2: say so in the chat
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
