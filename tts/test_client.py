"""Connects to server.py over stdio (like Claude Code does) and checks streaming latency. Plays audio."""

import asyncio
import sys
import time
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

HERE = Path(__file__).parent

LONG_FIRST = ("Although nobody in the village could quite remember when the old clock tower had last kept "
              "accurate time, everyone agreed that its crooked hands and soft hourly chime were part of home. "
              "The baker opened at six. Children walked to school in small groups.")

CASES = [
    ("short", "Done. The server now streams audio as it generates."),
    ("markdown", "**Fixed!** See `server.py` and [the docs](https://example.com) for details."),
    ("long first sentence", LONG_FIRST),
    ("multi-sentence", "First sentence is short. The second one is a little longer than the first. "
                       "And the third keeps going so we can check there are no gaps between chunks."),
]


def text_of(result):
    return " ".join(getattr(c, "text", str(c)) for c in result.content)


async def main():
    params = StdioServerParameters(command=sys.executable, args=[str(HERE / "server.py")])
    with open(HERE / "server_stderr.log", "w") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as s:
                await s.initialize()
                print("tools:", [x.name for x in (await s.list_tools()).tools])
                # wait for the model to load so we measure steady-state latency (as in a running session)
                await s.call_tool("speak", {"text": "Ready.", "wait": True})

                for name, text in CASES:
                    t = time.perf_counter()
                    r = await s.call_tool("speak", {"text": text, "wait": True})
                    print(f"{name:20} {text_of(r)}  [{time.perf_counter()-t:.1f}s total]")

                # interrupt: start a long one, cut it off with a new one
                await s.call_tool("speak", {"text": LONG_FIRST})
                await asyncio.sleep(1.5)
                r = await s.call_tool("speak", {"text": "Interrupted.", "interrupt": True, "wait": True})
                print(f"{'interrupt':20} {text_of(r)}")

                await s.call_tool("speak", {"text": LONG_FIRST})
                await asyncio.sleep(1.0)
                print(f"{'stop':20} {text_of(await s.call_tool('stop', {}))}")


if __name__ == "__main__":
    asyncio.run(main())
