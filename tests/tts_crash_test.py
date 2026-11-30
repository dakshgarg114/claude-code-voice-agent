"""7.2: the in-process kokoro-tts SDK MCP server must survive speak / stop / interrupts / chat switches.

Offline: no Claude, no Kokoro, no audio. The real `build_tts_server` (app/voice.py) runs behind the real
Agent SDK bridge (`SdkMcpBridge`, which is what the CLI's mcp_message control requests reach), and the
real `AppVoice` talks to `tests/fake_tts_server.py` over stdio instead of tts/server.py.

  .venv/bin/python tests/tts_crash_test.py

Checks:
  cause     the pre-7.2 AppVoice (entering the stdio client inside the tool handler) reproduces the
            crash from CVA 1.2.0: "stopped: Attempted to exit a cancel scope that isn't the current
            tasks's current cancel scope"
  fixed     the same sequence with the new AppVoice: the server stays up
  stress    concurrent speak / stop / interrupt (notifications/cancelled) / cancelled callers / idle
            unload (close) / replay, from different per-chat contexts: the server never stops
  cold      a speak that starts the TTS process and is interrupted while it loads: no crash, one process
  died      the TTS process dies mid-speak: a new one is started, the speak is retried once, a notice
  guard     the in-process server stopped anyway (old code, or killed mid-call): mcp_guard restarts it,
            replays the handshake, retries the call once, and reports it
"""
import asyncio
import contextlib
import contextvars
import logging
import os
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))

from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge  # noqa: E402

import mcp_guard  # noqa: E402
from voice import AppVoice, build_tts_server  # noqa: E402

FAKE = str(ROOT / "tests" / "fake_tts_server.py")
TMP = Path(tempfile.mkdtemp(prefix="cva-tts-crash-"))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


class LegacyVoice(AppVoice):
    """The pre-7.2 AppVoice: the stdio client is entered in whichever task calls first."""

    async def _ensure(self):
        if self._session:
            return self._session
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        params = StdioServerParameters(command=self.python, args=[self.server_script],
                                       env={**os.environ, "KOKORO_STATE_FILE": self.state_file})
        stack = contextlib.AsyncExitStack()
        quiet = stack.enter_context(open(os.devnull, "w"))
        read, write = await stack.enter_async_context(stdio_client(params, errlog=quiet))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._stack, self._session = stack, session
        return session

    @property
    def running(self):
        return self._session is not None

    async def close(self, keep_state=False):
        stack, self._session = getattr(self, "_stack", None), None
        if stack:
            with contextlib.suppress(BaseException):
                await stack.aclose()


class StubEngine:
    def __init__(self, voice):
        self.voice = voice
        self.notices = []

    def is_active(self):
        return True

    def tts_muted(self):
        return False

    def voice_notice(self, what, detail="", server="kokoro-tts"):
        self.notices.append((what, server, detail))


def new_voice(cls=AppVoice, **env):
    for k, v in env.items():
        os.environ[k] = str(v)
    n = len(list(TMP.iterdir()))
    return cls(str(TMP / f"state-{n}"), str(TMP / f"stop-{n}"), server_script=FAKE)


class Rig:
    """build_tts_server behind a real SdkMcpBridge, driven like the CLI drives it."""

    def __init__(self, voice, guard=False):
        self.engine = StubEngine(voice)
        cfg = build_tts_server(self.engine)
        self.bridge = SdkMcpBridge("kokoro-tts", cfg["instance"])
        self.ids = iter(range(1, 10 ** 6))
        self.restarts = []
        if guard:
            mcp_guard.guard_bridge(None, "kokoro-tts", bridge=self.bridge,
                                   on_restart=lambda n, c: self.restarts.append((n, c)))

    async def handshake(self):
        r = await self.bridge.handle({"jsonrpc": "2.0", "id": next(self.ids), "method": "initialize",
                                      "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                 "clientInfo": {"name": "claude-code", "version": "2"}}})
        await self.bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return r

    async def call(self, tool, args=None, rid=None):
        rid = rid if rid is not None else next(self.ids)
        try:
            r = await self.bridge.handle({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                          "params": {"name": tool, "arguments": args or {}}})
        except Exception as e:   # what Query turns into a JSON-RPC error for the CLI
            return {"error": {"message": str(e)}}
        return r

    async def cancel(self, rid):
        with contextlib.suppress(Exception):
            await self.bridge.handle({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                      "params": {"requestId": rid, "reason": "interrupted"}})

    @property
    def alive(self):
        s = self.bridge._session
        return s is not None and not s.finished

    async def close(self):
        await self.bridge.aclose()
        await self.engine.voice.close()


def text_of(r):
    if not isinstance(r, dict):
        return str(r)
    if "error" in r:
        return "ERROR " + r["error"].get("message", "")
    res = r.get("result") or {}
    t = " ".join(c.get("text", "") for c in res.get("content", []))
    return ("TOOL-ERROR " if res.get("isError") else "") + t


def ok_speak(r):
    t = text_of(r)
    return t.startswith("Speaking") and "ERROR" not in t


async def t_cause():
    rig = Rig(new_voice(LegacyVoice, FAKE_TTS_DELAY=0.05))
    await rig.handshake()
    first = await rig.call("speak", {"text": "hello there"})
    await asyncio.sleep(0.3)
    second = await rig.call("speak", {"text": "and again"})
    s = text_of(second)
    check("cause: the old AppVoice reproduces the 1.2.0 crash (first speak starts the TTS client inside the tool "
          "handler; the next call finds the server stopped)",
          ok_speak(first) and "stopped" in s and "cancel scope" in s and not rig.alive, f"first={text_of(first)!r} second={s!r}")
    await rig.close()


async def t_fixed():
    rig = Rig(new_voice(FAKE_TTS_DELAY=0.05))
    await rig.handshake()
    rs = [await rig.call("speak", {"text": f"line {i}"}) for i in range(12)]
    check("fixed: 12 speaks in a row, the first one starting the TTS process: all spoken, server up",
          all(ok_speak(r) for r in rs) and rig.alive and rig.engine.voice.starts == 1,
          [text_of(r) for r in rs if not ok_speak(r)][:2])
    await rig.close()
    check("fixed: close() from another task ends the TTS process (no leftover session)",
          not rig.engine.voice.running and rig.engine.voice._owner is None)


async def t_stress():
    log = TMP / "stress-pids.log"
    v = new_voice(FAKE_TTS_DELAY=0.25, FAKE_TTS_LOG=log)
    rig = Rig(v)
    await rig.handshake()
    rnd = random.Random(7)
    chats = [contextvars.copy_context() for _ in range(3)]   # 5.4: each chat's tasks run in its own context
    loop = asyncio.get_running_loop()
    errors, spoken, cancelled = [], 0, 0

    async def speak_one(i):
        nonlocal spoken
        r = await rig.call("speak", {"text": f"chat words {i}", "interrupt": bool(i % 2)}, rid=f"s{i}")
        if ok_speak(r):
            spoken += 1
        elif r is not None and "stopped" in text_of(r):
            errors.append(text_of(r))

    for rnd_i in range(25):
        tasks = []
        for j in range(4):
            i = rnd_i * 10 + j
            tasks.append(loop.create_task(speak_one(i), context=chats[j % 3]))
        await asyncio.sleep(rnd.uniform(0.0, 0.15))
        action = rnd.choice(["stop", "interrupt", "cancel_caller", "unload", "replay", "switch"])
        if action == "stop":
            tasks.append(loop.create_task(rig.call("stop")))
        elif action == "interrupt":          # the CLI cancels the in-flight speak (user interrupt / barge-in)
            await rig.cancel(f"s{rnd_i * 10}")
            cancelled += 1
        elif action == "cancel_caller":     # a chat switch / interrupt cancels the task that awaits
            tasks[1].cancel()
            cancelled += 1
        elif action == "unload":            # 5.2 idle unload, from another task
            tasks.append(loop.create_task(v.close()))
        elif action == "replay":            # item 3 replay calls the voice directly
            tasks.append(loop.create_task(v.speak("replayed line", interrupt=True)))
        elif action == "switch":            # stop speaking and talk from another chat's context
            tasks.append(loop.create_task(v.stop()))
            tasks.append(loop.create_task(speak_one(rnd_i * 10 + 9), context=chats[2]))
        await asyncio.gather(*tasks, return_exceptions=True)
        if not rig.alive:
            errors.append(f"server stopped after round {rnd_i} ({action})")
            break
    last = await rig.call("speak", {"text": "still here"})
    check("stress: 25 rounds of concurrent speak / stop / interrupt / cancelled callers / idle unload / replay / "
          "chat switches from 3 contexts: the server never stops",
          not errors and rig.alive and ok_speak(last), f"errors={errors[:2]} spoken={spoken} cancelled={cancelled}")
    check("stress: speeches got through", spoken >= 60, f"spoken={spoken}")
    await rig.close()
    await asyncio.sleep(0.3)
    pids = [int(x) for x in log.read_text().split()] if log.exists() else []
    leftover = []
    for pid in pids:
        try:
            os.kill(pid, 0)
            leftover.append(pid)
        except OSError:
            pass
    check("stress: every TTS process that was started has exited", pids and not leftover, f"started={len(pids)} left={leftover}")


async def t_cold():
    log = TMP / "cold-pids.log"
    v = new_voice(FAKE_TTS_DELAY=0.05, FAKE_TTS_START_DELAY=1.0, FAKE_TTS_LOG=log)
    rig = Rig(v)
    await rig.handshake()
    t = asyncio.get_running_loop().create_task(rig.call("speak", {"text": "first words"}, rid="cold1"))
    await asyncio.sleep(0.3)
    await rig.cancel("cold1")                     # interrupted while Kokoro "loads"
    await asyncio.sleep(0.1)
    t2 = asyncio.get_running_loop().create_task(rig.call("speak", {"text": "second"}, rid="cold2"))
    await asyncio.sleep(0.2)
    t2.cancel()                                   # and a chat switch cancels the next caller
    await asyncio.gather(t, t2, return_exceptions=True)
    r = await rig.call("speak", {"text": "third"})
    n = len(log.read_text().split()) if log.exists() else 0
    check("cold: speaks interrupted while the TTS process starts: no crash, the start finishes, one process",
          rig.alive and ok_speak(r) and v.starts == 1 and n == 1, f"r={text_of(r)!r} starts={v.starts} procs={n}")
    await rig.close()


async def t_died():
    flag = TMP / "die.flag"
    v = new_voice(FAKE_TTS_DELAY=0.05, FAKE_TTS_DIE_FLAG=flag, FAKE_TTS_START_DELAY=0)
    rig = Rig(v)
    v.on_restart = lambda reason: rig.engine.voice_notice("restarted", reason)
    await rig.handshake()
    a = await rig.call("speak", {"text": "before"})
    b = await rig.call("speak", {"text": "__die__"})     # the process dies mid-speak; the retry succeeds
    c = await rig.call("speak", {"text": "after"})
    check("died: the TTS process dies mid-speak: restarted, retried once, later speaks work",
          ok_speak(a) and ok_speak(b) and ok_speak(c) and v.starts == 2 and v.restarts == 1 and rig.alive,
          f"b={text_of(b)!r} starts={v.starts} restarts={v.restarts}")
    check("died: the app is told (a notice instead of silence)", [n[0] for n in rig.engine.notices] == ["restarted"],
          rig.engine.notices)
    await rig.close()


async def t_guard():
    # 1) the old code takes the in-process server down; the guard brings it back on the next message
    rig = Rig(new_voice(LegacyVoice, FAKE_TTS_DELAY=0.05), guard=True)
    await rig.handshake()
    first = await rig.call("speak", {"text": "hello"})
    await asyncio.sleep(0.3)
    crashed = not rig.alive
    second = await rig.call("speak", {"text": "after the crash"})
    third = await rig.call("list_voices")
    check("guard: a stopped in-process server is restarted (handshake replayed) and the call goes through",
          ok_speak(first) and crashed and ok_speak(second) and "af_heart" in text_of(third) and rig.alive,
          f"second={text_of(second)!r}")
    check("guard: the restart is reported with its cause", len(rig.restarts) >= 1 and "cancel scope" in rig.restarts[0][1],
          rig.restarts)
    await rig.close()
    # 2) the server dies while a call is in flight: that call is retried once on the new server
    v = new_voice(FAKE_TTS_DELAY=0.6)
    rig = Rig(v, guard=True)
    await rig.handshake()
    await rig.call("speak", {"text": "warm"})
    t = asyncio.get_running_loop().create_task(rig.call("speak", {"text": "in flight"}))
    await asyncio.sleep(0.2)
    rig.bridge._session._task.cancel()          # kill the in-process server under the running call
    r = await t
    check("guard: a call in flight when the server dies is retried once and succeeds",
          ok_speak(r) and rig.alive and len(rig.restarts) == 1, f"r={text_of(r)!r} restarts={rig.restarts}")
    await rig.close()
    # 3) guard_bridge on a client: finds the bridge on client._query, installs once, refuses unknown names
    from types import SimpleNamespace
    b = SdkMcpBridge("kokoro-tts", build_tts_server(StubEngine(new_voice()))["instance"])
    client = SimpleNamespace(_query=SimpleNamespace(_sdk_mcp_bridges={"kokoro-tts": b}))
    check("guard: installs on a client's bridge once; unknown servers are left alone",
          mcp_guard.guard_bridge(client, "kokoro-tts") and not mcp_guard.guard_bridge(client, "kokoro-tts")
          and not mcp_guard.guard_bridge(client, "nope") and not mcp_guard.guard_bridge(SimpleNamespace(), "kokoro-tts"))


async def main():
    failures = []

    class Catch(logging.Handler):
        def emit(self, record):
            failures.append(record.getMessage())
    logging.getLogger("claude_agent_sdk").addHandler(Catch(level=logging.ERROR))
    t0 = time.time()
    await t_cause()
    failures.clear()
    for t in (t_fixed, t_stress, t_cold, t_died):
        await t()
    check("no 'SDK MCP server failed' errors logged with the new AppVoice (fixed, stress, cold, died)",
          not failures, failures[:2])
    await t_guard()
    print(f"({time.time() - t0:.1f} s)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    asyncio.run(main())
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    sys.exit(1 if bad else 0)
