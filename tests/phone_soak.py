"""Phone connectivity harness, client side. Starts tests/phone_stub_server.py (real Engine/Api/PhoneServer,
fake Claude, synthetic speech) in its own process on a test port (default 8775, never the app's 8765)
and measures the phone protocol the way the page uses it. No Claude calls, no sound.

  .venv/bin/python tests/phone_soak.py                 # every test, quick settings
  .venv/bin/python tests/phone_soak.py load turn reconnect --hosts 127.0.0.1,192.168.1.78
  .venv/bin/python tests/phone_soak.py long --long-min 10
  .venv/bin/python tests/phone_soak.py --label before --json build/phone-soak/before.json

Tests: load (page + scripts + get_state), turn (first message: event latency, speech), multi (5 phones
at once), reconnect (60 open/close cycles + half-open connections like a phone that lost its network),
big (300 KB reply, 4 x 1.5 MB images), pause (SIGSTOP/SIGCONT the server like a Mac sleeping), throttle
(a slow, laggy link with stalls, through a local TCP proxy), authfail (an expired Claude login), long
(a socket held for --long-min minutes with a turn every 30 s). Every test runs once per --hosts address.
Prints one line per number and PASS/FAIL checks; exit code 1 on any FAIL.
"""

import argparse
import asyncio
import base64
import json
import os
import random
import re
import signal
import statistics
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "soak-token"
COOKIE = {"Cookie": f"va_phone={TOKEN}"}
RESULTS, NUMBERS = [], {}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def num(key, value, unit=""):
    NUMBERS[key] = value
    print(f"  {key:<44} {value}{(' ' + unit) if unit else ''}", flush=True)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))], 1)


# ---------------------------------------------------------------- the stub server process

class Server:
    def __init__(self, port, hosts, extra=()):
        self.port, self.hosts = port, hosts
        args = [sys.executable, str(ROOT / "tests" / "phone_stub_server.py"), "--port", str(port),
                "--hosts", ",".join(hosts), "--token", TOKEN, *extra]
        self.log = open(f"/tmp/cva-phone-stub-{port}.log", "w")
        self.p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=self.log, text=True)
        t = time.time()
        while time.time() - t < 60:
            line = self.p.stdout.readline()
            if line.startswith("READY"):
                return
            if not line and self.p.poll() is not None:
                break
        raise RuntimeError(f"stub server did not start (see {self.log.name})")

    def stats(self):
        return httpx.get(f"http://127.0.0.1:{self.port + 1}/", timeout=5).json()

    def stop(self):
        self.p.send_signal(signal.SIGCONT)
        self.p.terminate()
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()

    def log_text(self):
        self.log.flush()
        return Path(self.log.name).read_text(errors="replace")


# ---------------------------------------------------------------- a throttling TCP proxy

class Proxy:
    """127.0.0.1:<port> -> target. kbps: link speed per direction (shared by every connection, like
    one phone radio); delay_ms: one-way latency; stall: chance per second of the link freezing for
    stall_s (a burst of loss + retransmits). blackhole() keeps sockets open but forwards nothing (a
    phone that lost its network without a FIN); kill() resets every connection."""

    def __init__(self, target_host, target_port, kbps=0, delay_ms=0, stall=0.0, stall_s=1.5):
        self.th, self.tp = target_host, target_port
        self.kbps, self.delay, self.stall, self.stall_s = kbps, delay_ms / 1000, stall, stall_s
        self.conns, self.black, self.frozen_until = [], False, 0.0
        self.next_free = {"up": 0.0, "down": 0.0}

    async def start(self):
        self.srv = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.srv.sockets[0].getsockname()[1]
        if self.stall:
            asyncio.get_running_loop().create_task(self._staller())
        return self

    async def _staller(self):
        while True:
            await asyncio.sleep(1)
            if random.random() < self.stall:
                self.frozen_until = time.monotonic() + self.stall_s

    async def _client(self, cr, cw):
        try:
            sr, sw = await asyncio.open_connection(self.th, self.tp)
        except OSError:
            cw.close()
            return
        pair = (cw, sw)
        self.conns.append(pair)
        await asyncio.gather(self._pipe(cr, sw, "up"), self._pipe(sr, cw, "down"), return_exceptions=True)
        for w in pair:
            w.close()
        if pair in self.conns:
            self.conns.remove(pair)

    async def _pipe(self, r, w, d):
        q = asyncio.Queue()

        async def deliver():
            while True:
                due, data = await q.get()
                if data is None:
                    w.close()
                    return
                while True:
                    now = time.monotonic()
                    wait = max(due - now, self.frozen_until - now)
                    if self.black:
                        wait = 0.2
                    if wait <= 0:
                        break
                    await asyncio.sleep(wait)
                w.write(data)
                await w.drain()

        t = asyncio.get_running_loop().create_task(deliver())
        try:
            while True:
                data = await r.read(16384)
                if not data:
                    break
                now = time.monotonic()
                if self.kbps:
                    start = max(now, self.next_free[d])
                    self.next_free[d] = start + len(data) * 8 / (self.kbps * 1000)
                    due = self.next_free[d] + self.delay
                else:
                    due = now + self.delay
                q.put_nowait((due, data))
        except (OSError, asyncio.CancelledError):
            pass
        while self.black:                 # a vanished phone sends no FIN: keep the other side open
            await asyncio.sleep(0.2)
        q.put_nowait((0, None))
        await t

    def kill(self):
        for cw, sw in list(self.conns):
            for w in (cw, sw):
                try:
                    w.transport.abort()
                except Exception:
                    pass
        self.conns.clear()


# ---------------------------------------------------------------- phone-side protocol

class SSE:
    """One /events or /audio/out stream, read in a task. Records (recv time, event name, data)."""

    def __init__(self, base, path, client=None):
        self.base, self.path = base, path
        self.items, self.connected, self.closed, self.error = [], asyncio.Event(), False, None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(10, read=None))
        self.task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self):
        try:
            async with self.client.stream("GET", self.base + self.path, headers=COOKIE) as r:
                if r.status_code != 200:
                    self.error = f"HTTP {r.status_code}"
                    return
                ev, data = "message", []
                async for line in r.aiter_lines():
                    if line.startswith(":"):
                        self.connected.set()
                        self.items.append((time.time(), "comment", line))
                    elif line.startswith("event:"):
                        ev = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif line.startswith("id:") or line.startswith("retry:"):
                        pass
                    elif line == "":
                        if data:
                            self.connected.set()
                            self.items.append((time.time(), ev, "\n".join(data)))
                        ev, data = "message", []
        except (httpx.HTTPError, OSError) as e:
            self.error = repr(e)
        except asyncio.CancelledError:
            pass
        finally:
            self.closed = True

    def events(self):
        out = []
        for t, ev, d in self.items:
            if ev == "message":
                try:
                    out.append((t, json.loads(d)))
                except ValueError:
                    pass
        return out

    async def close(self):
        self.task.cancel()
        try:
            await self.task
        except BaseException:
            pass
        await self.client.aclose()


async def rpc(base, method, *args, timeout=30):
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(base + "/rpc", json={"method": method, "args": list(args)}, headers=COOKIE)
        return r.status_code, r.json()


async def wait_until(cond, timeout):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


def latencies(sse, since):
    return [(t - ev["_t"]) * 1000 for t, ev in sse.events() if "_t" in ev and t >= since]


async def one_turn(base, phones, text, timeout=60):
    """phones: [(events SSE, audio SSE or None)]. Sends `text` from the first one and waits for
    turn_done on every phone. Returns per-phone dicts."""
    t0 = time.time()
    await rpc(base, "send_text", text)
    done = await wait_until(lambda: all(any(e.get("type") == "turn_done" and t >= t0 for t, e in ev.events())
                                        for ev, _a in phones), timeout)
    if "quiet" not in text and "big" not in text:   # and for the end of the speech
        await wait_until(lambda: all(any(k == "end" and t >= t0 for t, k, _d in au.items)
                                     for _e, au in phones if au), timeout)
    out = []
    for ev, au in phones:
        td = [t for t, e in ev.events() if e.get("type") == "turn_done" and t >= t0]
        pcm = [(t, d) for t, kind, d in (au.items if au else []) if kind in ("pcm", "ulaw") and t >= t0]
        ends = [t for t, kind, d in (au.items if au else []) if kind == "end" and t >= t0]
        out.append({"done": done, "turn_done_s": round(td[0] - t0, 2) if td else None,
                    "lat": latencies(ev, t0), "audio_kb": round(sum(len(d) for _t, d in pcm) / 1024),
                    "audio_end_s": round(ends[0] - t0, 2) if ends else None,
                    "events": len([1 for t, _ in ev.events() if t >= t0])})
    return out


# ---------------------------------------------------------------- tests

async def t_load(base, tag):
    async with httpx.AsyncClient(timeout=30, headers={"Accept-Encoding": "gzip"}) as c:
        t0 = time.time()
        r = await c.get(base + f"/?token={TOKEN}")
        html_ms = (time.time() - t0) * 1000
        check(f"[{tag}] page loads", r.status_code == 200, r.status_code)
        wire = int(r.headers.get("content-length") or len(r.content))
        names = re.findall(r'<script src="([^"]+)"', r.text) + re.findall(r'<link[^>]+href="([^"]+\.css)"', r.text)
        names = [n if n.startswith("/") else "/" + n for n in names if not n.startswith("http")]
        sem = asyncio.Semaphore(6)            # a browser opens at most 6 connections per host

        async def get(n):
            async with sem:
                rr = await c.get(base + n, headers=COOKIE)
                return int(rr.headers.get("content-length") or len(rr.content)), rr.status_code

        res = await asyncio.gather(*[get(n) for n in names])
        assets_ms = (time.time() - t0) * 1000
        wire += sum(b for b, _ in res)
        t1 = time.time()
        rs = await c.post(base + "/rpc", json={"method": "get_state", "args": []}, headers=COOKIE)
        state_ms = (time.time() - t1) * 1000
        state_wire = int(rs.headers.get("content-length") or len(rs.content))
    num(f"{tag}.load.html_ms", round(html_ms, 1), "ms")
    num(f"{tag}.load.page_and_scripts_ms", round(assets_ms, 1), "ms")
    num(f"{tag}.load.page_and_scripts_kb_on_wire", round(wire / 1024), "KB")
    num(f"{tag}.load.get_state_ms", round(state_ms, 1), "ms")
    num(f"{tag}.load.get_state_kb_on_wire", round(state_wire / 1024), "KB")
    check(f"[{tag}] scripts load", all(s == 200 for _, s in res), res)


async def heartbeat(base, cid):
    """What the page does every 10 s (POST /alive); older servers answer 404, which is fine."""
    async with httpx.AsyncClient(timeout=10) as c:
        while True:
            try:
                await c.post(base + "/alive", headers={**COOKIE, "X-CVA-Client": cid})
            except httpx.HTTPError:
                pass
            await asyncio.sleep(10)


async def open_phone(base, audio=True):
    cid = f"soak{random.randrange(1 << 30):x}"
    ev = SSE(base, f"/events?cid={cid}")
    au = SSE(base, f"/audio/out?cid={cid}") if audio else None
    ev.hb = asyncio.get_running_loop().create_task(heartbeat(base, cid))
    await asyncio.wait_for(ev.connected.wait(), 10)
    if au:
        await asyncio.wait_for(au.connected.wait(), 10)
    return ev, au


async def close_phone(p):
    if getattr(p[0], "hb", None):
        p[0].hb.cancel()
    for s in p:
        if s:
            await s.close()


async def t_turn(base, tag, server, nclients=1):
    phones = [await open_phone(base) for _ in range(nclients)]
    await asyncio.sleep(0.3)
    st = server.stats()
    check(f"[{tag}] {nclients} phone(s) registered", st["events"] == nclients and st["audio"] == nclients, st)
    r = await one_turn(base, phones, "hello first message")
    lat = [x for p in r for x in p["lat"]]
    pre = f"{tag}.turn{'' if nclients == 1 else f'.{nclients}phones'}"
    num(pre + ".event_latency_p50_ms", pct(lat, 50), "ms")
    num(pre + ".event_latency_p95_ms", pct(lat, 95), "ms")
    num(pre + ".event_latency_max_ms", round(max(lat), 1) if lat else None, "ms")
    num(pre + ".turn_done_s", max((p["turn_done_s"] or 999) for p in r), "s")
    num(pre + ".speech_kb_per_phone", r[0]["audio_kb"], "KB")
    num(pre + ".speech_end_s", r[0]["audio_end_s"], "s")
    check(f"[{tag}] every phone got turn_done", all(p["done"] for p in r), r)
    check(f"[{tag}] every phone got the speech", all(p["audio_kb"] > 0 for p in r), [p["audio_kb"] for p in r])
    # a second message on the same streams
    r2 = await one_turn(base, phones, "quiet second message")
    check(f"[{tag}] second message works on the same streams", all(p["done"] for p in r2))
    for p in phones:
        await close_phone(p)


async def t_reconnect(base, tag, server, cycles=60):
    t0 = time.time()
    fails = 0
    for i in range(cycles):
        try:
            p = await open_phone(base, audio=(i % 2 == 0))
        except Exception:
            fails += 1
            continue
        await asyncio.sleep(random.uniform(0, 0.05))
        await close_phone(p)
    num(f"{tag}.reconnect.cycles_per_s", round(cycles / (time.time() - t0), 1))
    check(f"[{tag}] {cycles} reconnect cycles all connected", fails == 0, f"{fails} failed")
    t1 = time.monotonic()
    ok = await wait_until(lambda: (lambda s: s["events"] == 0 and s["audio"] == 0)(server.stats()), 30)
    num(f"{tag}.reconnect.server_cleanup_s", round(time.monotonic() - t1, 1) if ok else ">30", "s")
    st = server.stats()
    check(f"[{tag}] server forgets closed streams", ok, st)
    check(f"[{tag}] the TTS goes back to the Mac when no phone listens", not st["sink_is_phone"], st["sink"])
    # half-open: the phone loses its network (no FIN): the proxy keeps the sockets but forwards nothing
    host, port = base.split("//")[1].rsplit(":", 1)
    px = await Proxy(host, int(port)).start()
    pbase = f"http://127.0.0.1:{px.port}"
    p = await open_phone(pbase)
    await asyncio.sleep(0.3)
    px.black = True
    await close_phone(p)              # the client side goes away; the server's sockets stay open
    t2 = time.monotonic()
    ok2 = await wait_until(lambda: (lambda s: s["events"] == 0 and s["audio"] == 0)(server.stats()), 90)
    num(f"{tag}.reconnect.half_open_cleanup_s", round(time.monotonic() - t2, 1) if ok2 else ">90", "s")
    check(f"[{tag}] server drops a half-open phone within 90 s", ok2, server.stats())
    px.black = False
    px.kill()
    px.srv.close()


async def t_big(base, tag, server):
    p = await open_phone(base, audio=False)
    t0 = time.time()
    r = await one_turn(base, [p], "big reply please")
    big = [(t, e) for t, e in p[0].events() if e.get("type") == "message" and len((e.get("message") or {}).get("text") or "") > 200_000]
    num(f"{tag}.big.reply_300kb_delivery_ms", round((big[0][0] - big[0][1]["_t"]) * 1000, 1) if big else None, "ms")
    check(f"[{tag}] 300 KB reply arrives", bool(big) and r[0]["done"])
    png = make_png(700, 700)
    imgs = [{"data": base64.b64encode(png).decode(), "media_type": "image/png"} for _ in range(4)]
    t1 = time.time()
    code, _ = await rpc(base, "send_text", "quiet look at these", imgs)
    num(f"{tag}.big.send_4_images_ms", round((time.time() - t1) * 1000, 1), "ms")
    num(f"{tag}.big.images_mb", round(sum(len(i["data"]) for i in imgs) / 1e6, 1), "MB")
    ok = await wait_until(lambda: any(e.get("type") == "turn_done" and t >= t1 for t, e in p[0].events()), 30)
    check(f"[{tag}] message with 4 images goes through", code == 200 and ok, code)
    await close_phone(p)


def make_png(w, h):
    raw = b"".join(b"\x00" + os.urandom(w * 3) for _ in range(h))

    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


async def t_pause(base, tag, server, secs=20):
    p = await open_phone(base)
    await asyncio.sleep(0.3)
    server.p.send_signal(signal.SIGSTOP)
    await asyncio.sleep(secs)
    server.p.send_signal(signal.SIGCONT)
    await asyncio.sleep(1)
    alive = not p[0].closed and not p[1].closed
    check(f"[{tag}] streams survive a {secs} s server freeze (Mac sleep)", alive, (p[0].error, p[1].error))
    t0 = time.time()
    r = await one_turn(base, [p], "hello after sleep", timeout=30)
    check(f"[{tag}] a message after the freeze reaches the phone", r[0]["done"], r[0])
    num(f"{tag}.pause.turn_done_after_freeze_s", r[0]["turn_done_s"], "s")
    await close_phone(p)
    # a new phone during the freeze: does it connect once the Mac wakes up?
    server.p.send_signal(signal.SIGSTOP)
    ev = SSE(base, "/events")
    await asyncio.sleep(5)
    server.p.send_signal(signal.SIGCONT)
    t1 = time.monotonic()
    try:
        await asyncio.wait_for(ev.connected.wait(), 15)
        num(f"{tag}.pause.connect_during_freeze_ready_s", round(time.monotonic() - t1, 2), "s after wake")
        check(f"[{tag}] a phone connecting during the freeze gets in after wake", True)
    except asyncio.TimeoutError:
        check(f"[{tag}] a phone connecting during the freeze gets in after wake", False, ev.error)
    await ev.close()
    del t0


async def t_throttle(base, tag, server, kbps=800, delay_ms=80, stall=0.1):
    host, port = base.split("//")[1].rsplit(":", 1)
    px = await Proxy(host, int(port), kbps=kbps, delay_ms=delay_ms, stall=stall).start()
    pbase = f"http://127.0.0.1:{px.port}"
    try:
        t0 = time.time()
        async with httpx.AsyncClient(timeout=120, headers={"Accept-Encoding": "gzip", **COOKIE}) as c:
            await c.get(pbase + "/")
            rs = await c.post(pbase + "/rpc", json={"method": "get_state", "args": []})
        num(f"{tag}.throttle.page_plus_state_s", round(time.time() - t0, 2), f"s ({kbps} kbit/s, {delay_ms} ms)")
        check(f"[{tag}] slow link: page + state load", rs.status_code == 200)
        p = await open_phone(pbase)
        r = await one_turn(pbase, [p], "hello over a slow link", timeout=120)
        lat = r[0]["lat"]
        num(f"{tag}.throttle.event_latency_p50_ms", pct(lat, 50), "ms")
        num(f"{tag}.throttle.event_latency_p95_ms", pct(lat, 95), "ms")
        num(f"{tag}.throttle.event_latency_max_ms", round(max(lat), 1) if lat else None, "ms")
        num(f"{tag}.throttle.turn_done_s", r[0]["turn_done_s"], "s")
        num(f"{tag}.throttle.speech_end_s", r[0]["audio_end_s"], "s")
        check(f"[{tag}] slow link: the turn completes", r[0]["done"])
        await close_phone(p)
    finally:
        px.kill()
        px.srv.close()


async def t_authfail(base, tag, server):
    for word in ("authfail", "authraw"):        # result + exit (the real CLI), and the exit alone
        await one_authfail(base, f"{tag}.{word}", server, word)


async def one_authfail(base, tag, server, word):
    p = await open_phone(base, audio=False)
    t0 = time.time()
    await rpc(base, "send_text", f"{word} hello")
    ok = await wait_until(lambda: any(e.get("type") == "message" and (e.get("message") or {}).get("kind") == "error"
                                      for t, e in p[0].events() if t >= t0), 30)
    await wait_until(lambda: not server.stats()["busy"], 30)
    await asyncio.sleep(3)                     # any retries would show up by now
    errs = [(round(t - t0, 1), (e["message"].get("text") or "")[:160]) for t, e in p[0].events()
            if t >= t0 and e.get("type") == "message" and e["message"].get("kind") in ("error", "note")]
    num(f"{tag}.authfail.first_error_s", errs[0][0] if errs else None, "s")
    num(f"{tag}.authfail.error_messages", len(errs))
    check(f"[{tag}] expired login: an error reaches the phone", ok, errs)
    check(f"[{tag}] expired login: the error says to sign in again",
          any("sign in" in t.lower() or "auth login" in t.lower() for _, t in errs), errs)
    check(f"[{tag}] expired login: not retried over and over", len(errs) <= 1, errs)
    check(f"[{tag}] expired login: the chat is not left busy", not server.stats()["busy"])
    await close_phone(p)


async def t_long(base, tag, server, minutes):
    p = await open_phone(base)
    t0 = time.monotonic()
    turns, failed, gaps = 0, 0, []
    last = time.time()
    while time.monotonic() - t0 < minutes * 60:
        await asyncio.sleep(30)
        r = await one_turn(base, [p], ("hello" if turns % 3 == 0 else "quiet") + f" long {turns}", timeout=60)
        turns += 1
        failed += 0 if r[0]["done"] else 1
        times = [t for t, *_ in p[0].items if t > last]
        prev = last
        for t in times:
            gaps.append(t - prev)
            prev = t
        last = time.time()
        if p[0].closed or p[1].closed:
            break
    num(f"{tag}.long.minutes", round((time.monotonic() - t0) / 60, 1))
    num(f"{tag}.long.turns", turns)
    num(f"{tag}.long.max_silence_s", round(max(gaps), 1) if gaps else None, "s")
    check(f"[{tag}] long socket stays open", not p[0].closed and not p[1].closed, (p[0].error, p[1].error))
    check(f"[{tag}] every turn on the long socket arrived", failed == 0, f"{failed}/{turns} failed")
    st = server.stats()
    num(f"{tag}.long.server_threads", st["threads"])
    num(f"{tag}.long.server_fds", st["fds"])
    await close_phone(p)


TESTS = ["load", "turn", "multi", "reconnect", "big", "pause", "throttle", "authfail"]


async def run(args):
    hosts = [h for h in args.hosts.split(",") if h]
    names = args.tests or TESTS
    server = Server(args.port, hosts, ["--chat-kb", str(args.chat_kb)])
    try:
        for h in hosts:
            tag = {"127.0.0.1": "local"}.get(h, "tailscale" if h.startswith("100.") else "lan")
            base = f"http://{h}:{args.port}"
            print(f"== {tag} ({base})", flush=True)
            for n in names:
                if n in ("pause", "throttle", "long", "authfail", "big") and h != hosts[0]:
                    continue        # address-independent: once is enough
                try:
                    if n == "load":
                        await t_load(base, tag)
                    elif n == "turn":
                        await t_turn(base, tag, server)
                    elif n == "multi":
                        await t_turn(base, tag, server, nclients=5)
                    elif n == "reconnect":
                        await t_reconnect(base, tag, server, args.cycles)
                    elif n == "big":
                        await t_big(base, tag, server)
                    elif n == "pause":
                        await t_pause(base, tag, server)
                    elif n == "throttle":
                        await t_throttle(base, tag, server)
                    elif n == "authfail":
                        await t_authfail(base, tag, server)
                    elif n == "long":
                        await t_long(base, tag, server, args.long_min)
                except Exception as e:
                    check(f"[{tag}] {n} ran without crashing", False, repr(e))
    finally:
        server.stop()
    log = server.log_text()
    phone_lines = [ln for ln in log.splitlines() if ln.startswith("phone")]
    print(f"server log: {len(phone_lines)} phone lines; last: {phone_lines[-5:]}")
    check("server log has no tracebacks from the phone server", "web_server.py" not in log or "Traceback" not in log)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tests", nargs="*", help=" ".join(TESTS + ["long"]))
    ap.add_argument("--port", type=int, default=8775)
    ap.add_argument("--hosts", default="127.0.0.1")
    ap.add_argument("--chat-kb", type=int, default=700)
    ap.add_argument("--cycles", type=int, default=60)
    ap.add_argument("--long-min", type=float, default=10)
    ap.add_argument("--label", default="run")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    if args.port == 8765:
        sys.exit("port 8765 is the installed app's: use another one")
    asyncio.run(run(args))
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({"label": args.label, "numbers": NUMBERS,
                                               "results": RESULTS}, indent=1))
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
