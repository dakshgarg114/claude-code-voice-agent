"""Speak text through the kokoro-tts MCP server from the command line.

  .venv/bin/python say.py "Hello there"
"""

import asyncio
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

HERE = Path(__file__).parent


async def main(text: str):
    params = StdioServerParameters(command=sys.executable, args=[str(HERE / "server.py")])
    with open("/dev/null", "w") as quiet:  # hide model-loading noise from the server's stderr
        async with stdio_client(params, errlog=quiet) as (read, write):
            async with ClientSession(read, write) as s:
                await s.initialize()
                r = await s.call_tool("speak", {"text": text, "wait": True})
                print(" ".join(getattr(c, "text", "") for c in r.content))


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or sys.stdin.read()))
