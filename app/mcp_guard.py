"""7.2: keep an in-process SDK MCP server (kokoro-tts) alive for the whole session.

The Agent SDK runs each in-process server behind an `SdkMcpBridge`. If the server's `run()` stops
underneath the CLI (a tool crashed it), the bridge answers every later message with "SDK MCP server
'<name>' stopped: ...", and the CLI never re-initializes a server whose handshake once succeeded, so the
voice would be gone until a new Claude session starts.

`guard_bridge(client, name, on_restart)` wraps that bridge's `handle`:
- before a message, if the session has finished, it starts a new session and replays the handshake the
  CLI sent first (`initialize` + `notifications/initialized`), then delivers the message;
- if a `tools/call` fails because the session died while it ran, it restarts and retries it once;
- `on_restart(name, cause)` is told every time (the app shows a small notice).

It relies on the bridge's private `_session` / `_server` / `_closed` (claude-agent-sdk 0.2.x). If those
change, the guard does nothing and returns False, and the server behaves as before.
"""

import asyncio
import contextlib
import copy
import itertools
import sys

DEFAULT_INIT = {"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "cva-mcp-guard", "version": "1"}}
_ids = itertools.count(1)


def _bridge(client, name):
    q = getattr(client, "_query", None)
    bridges = getattr(q, "_sdk_mcp_bridges", None) or {}
    return bridges.get(name)


def guard_bridge(client, name: str, on_restart=None, bridge=None) -> bool:
    """Wrap the SDK bridge of in-process server `name` on `client` (or the given `bridge`)."""
    bridge = bridge or _bridge(client, name)
    if bridge is None or getattr(bridge, "_cva_guard", None) is not None:
        return False
    if not all(hasattr(bridge, a) for a in ("_session", "_server", "_closed", "handle")):
        return False
    try:
        from claude_agent_sdk._internal.sdk_mcp_bridge import _Session
    except Exception:
        return False
    orig = bridge.handle
    state = {"init": None, "restarts": 0, "lock": None}
    bridge._cva_guard = state

    def dead() -> bool:
        s = bridge._session
        return s is not None and s.finished and not bridge._closed

    async def restart(cause):
        if state["lock"] is None:
            state["lock"] = asyncio.Lock()
        async with state["lock"]:
            if not dead():           # another message restarted it already
                return
            old = bridge._session
            new = _Session(bridge.name, bridge._server)
            bridge._session = new
            with contextlib.suppress(Exception):
                await old.aclose()
            params = copy.deepcopy((state["init"] or {}).get("params") or DEFAULT_INIT)
            pending = await new.submit({"jsonrpc": "2.0", "id": f"cva-reinit-{next(_ids)}",
                                        "method": "initialize", "params": params})
            if pending is not None:
                await asyncio.wait_for(pending.wait(), 15)
            await new.submit({"jsonrpc": "2.0", "method": "notifications/initialized"})
            state["restarts"] += 1
            print(f"mcp guard: restarted the in-process '{bridge.name}' server ({cause})", file=sys.stderr, flush=True)
            if on_restart:
                with contextlib.suppress(Exception):
                    on_restart(bridge.name, str(cause))

    async def handle(message):
        method = message.get("method")
        if method == "initialize":
            state["init"] = copy.deepcopy(message)
        elif dead():
            await restart(bridge._session.failure or "its run() returned")
        try:
            return await orig(message)
        except Exception:
            if method != "tools/call" or not dead():
                raise
            await restart(bridge._session.failure or "it stopped during a tool call")
            return await orig(message)       # once

    bridge.handle = handle
    return True
