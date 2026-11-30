"""A tiny stand-in for tts/server.py (same tool names and arguments, no Kokoro, no audio), for
tests/tts_crash_test.py. Env:
  FAKE_TTS_DELAY        seconds each speak takes (default 0.05)
  FAKE_TTS_START_DELAY  seconds to sleep before serving (a slow model load)
  FAKE_TTS_DIE_FLAG     a file path: the first speak of "__die__" creates it and kills the process
  FAKE_TTS_LOG          a file each process appends its pid to when it starts
"""
import asyncio
import os
import time

from mcp.server.mcpserver import MCPServer

mcp = MCPServer(name="kokoro-tts")


@mcp.tool()
async def speak(text: str, voice: str | None = None, speed: float | None = None,
                interrupt: bool = False, wait: bool = False) -> str:
    """Pretend to speak."""
    flag = os.environ.get("FAKE_TTS_DIE_FLAG")
    if text == "__die__" and flag and not os.path.exists(flag):
        open(flag, "w").close()
        os._exit(3)
    await asyncio.sleep(float(os.environ.get("FAKE_TTS_DELAY", "0.05")))
    return f"Speaking {len(text.split())} words with {voice or 'af_heart'} (now)."


@mcp.tool()
def stop() -> str:
    """Stop."""
    return "Stopped. Cleared 0 queued item(s)."


@mcp.tool()
def list_voices() -> dict[str, str]:
    """Voices."""
    return {"af_heart": "fake"}


if __name__ == "__main__":
    if os.environ.get("FAKE_TTS_LOG"):
        with open(os.environ["FAKE_TTS_LOG"], "a") as f:
            f.write(f"{os.getpid()}\n")
    time.sleep(float(os.environ.get("FAKE_TTS_START_DELAY", "0")))
    mcp.run("stdio")
