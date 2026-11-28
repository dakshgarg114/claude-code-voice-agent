"""The app's own voice: a kokoro-tts MCP server the app talks to directly (not through Claude).

Used to replay a message (item 3: audio is never saved, it is regenerated from the text) and for
anything else the app needs to say itself. It runs as a separate server process with its own
state/stop files, so the mic still ignores it while it talks and the stop button still works.
"""

import asyncio
import contextlib
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TTS_SERVER = HERE.parent / "tts" / "server.py"


class AppVoice:
    def __init__(self, state_file: str, stop_file: str, mute: bool = False, python: str | None = None):
        self.state_file = state_file
        self.stop_file = stop_file
        self.mute = mute
        self.python = python or sys.executable
        self._session = None
        self._stack = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        if self._session:
            return self._session
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = {**os.environ, "KOKORO_STATE_FILE": self.state_file, "KOKORO_STOP_FILE": self.stop_file}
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
        return session

    async def speak(self, text: str, interrupt: bool = True, wait: bool = False) -> str:
        async with self._lock:
            session = await self._ensure()
        r = await session.call_tool("speak", {"text": text, "interrupt": interrupt, "wait": wait})
        return " ".join(getattr(c, "text", "") for c in r.content)

    async def stop(self):
        if self._session:
            with contextlib.suppress(Exception):
                await self._session.call_tool("stop", {})

    async def close(self):
        if self._stack:
            stack, self._stack, self._session = self._stack, None, None
            with contextlib.suppress(Exception):
                await stack.aclose()
