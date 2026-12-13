"""Phone connectivity harness, client side. Starts tests/phone_stub_server.py (real Engine/Api/PhoneServer,
fake Claude, synthetic speech) in its own process on a test port (default 8775, never the app's 8765)
and measures the phone protocol the way the page uses it. No Claude calls, no sound.

  .venv/bin/python tests/phone_soak.py                 # every test, quick settings
  .venv/bin/python tests/phone_soak.py load turn reconnect --hosts 127.0.0.1,192.168.1.78
  .venv/bin/python tests/phone_soak.py long --long-min 10
  .venv/bin/python tests/phone_soak.py --label before --json build/phone-soak/before.json

11.1a: the phone runs the Mac window's UI; this client does what phone_bridge.js does: one /events
stream (the engine's own events; big ones fetched from /big/<id>), /rpc calls, speech clips by URL,
hands-free voice chat (/mic + 200 ms /audio/in chunks).

Tests: load (page + scripts + get_state), turn (first message: event latency, speech clips), multi (5 phones
at once), reconnect (60 open/close cycles + half-open connections like a phone that lost its network),
big (300 KB reply by URL, 5 s of voice chat in 200 ms chunks), pause (SIGSTOP/SIGCONT the server like a Mac sleeping), throttle
(a slow, laggy link with stalls, through a local TCP proxy), authfail (an expired Claude login), long
(a socket held for --long-min minutes with a turn every 30 s). Every test runs once per --hosts address.
Prints one line per number and PASS/FAIL checks; exit code 1 on any FAIL.
"""

import argparse
import asyncio
import json
import os
import random
import re
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import numpy as np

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
    """The phone's one /events stream, read in a task: items are (recv time, event name, data)."""

    def __init__(self, base, path):
        self.base, self.path = base, path
        self.items, self.connected, self.closed, self.error = [], asyncio.Event(), False, None
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(10, read=None))
        self.task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self):
        try:
            async with self.client.stream("GET", self.base + self.path, headers=COOKIE) as r:
                if r.status_code != 200:
                    self.error = f"HTTP {r.status_code}"
                    return
                self.t_headers = time.time()
                ev, data = "message", []
                async for line in r.aiter_lines():
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        ev = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif line == "" and data:
                        self.items.append((time.time(), ev, "\n".join(data)))
                        self.connected.set()
                        ev, data = "message", []
                    elif line == "":
                        ev = "message"
        except (httpx.HTTPError, OSError) as e:
            self.error = repr(e)
        except asyncio.CancelledError:
            pass
        finally:
            self.closed = True

    def events(self, since=0.0):
        out = []
        for t, ev, d in self.items:
            if ev == "message" and t >= since:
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


_rid = [0]


async def rpc(base, method, *args, timeout=60):
    """What api.<method>(...) does on the phone: POST /rpc with a request id. Returns (status, result)."""
    _rid[0] += 1
    async with httpx.AsyncClient(timeout=timeout, headers={"Accept-Encoding": "gzip"}) as c:
        r = await c.post(base + "/rpc", json={"method": method, "args": list(args), "rid": f"soak-{_rid[0]}"},
                         headers=COOKIE)
        try:
            return r.status_code, r.json().get("result"), int(r.headers.get("content-length") or len(r.content))
        except ValueError:
            return r.status_code, None, 0


async def wait_until(cond, timeout):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


class Phone:
    """What the page does: one event stream (?cid, ?audio), a heartbeat every 15 s, and it fetches
    each speech clip it's told about."""

    def __init__(self, base, audio=True):
        self.base, self.cid = base, f"soak{random.randrange(1 << 30):x}"
        self.ev = SSE(base, f"/events?cid={self.cid}&audio={int(audio)}")
        self.clips, self.clip_bytes = [], 0         # (fetched time, bytes)
        self.fetched = set()
        self.bigs = {}                               # url -> (fetched time, event)
        loop = asyncio.get_running_loop()
        self.hb = loop.create_task(self._heartbeat())
        self.fetcher = loop.create_task(self._fetch_clips()) if audio else None
        self.big_fetcher = loop.create_task(self._fetch_bigs())

    async def _fetch_bigs(self):      # {"type": "_big", "url"}: the bridge fetches it (gzipped) and delivers it
        async with httpx.AsyncClient(timeout=60, headers={"Accept-Encoding": "gzip"}) as c:
            while True:
                for _t, e in self.ev.events():
                    if e.get("type") == "_big" and e["url"] not in self.bigs:
                        try:
                            r = await c.get(self.base + e["url"], headers=COOKIE)
                            self.bigs[e["url"]] = (time.time(), r.json() if r.status_code == 200 else None)
                        except (httpx.HTTPError, ValueError):
                            pass
                await asyncio.sleep(0.05)

    def events(self, since=0.0):
        """The events as the page's UI gets them (big ones replaced by what was fetched)."""
        out = []
        for t, e in self.ev.events(since):
            if e.get("type") == "_big":
                got = self.bigs.get(e["url"])
                if got and got[1]:
                    out.append(got)
            else:
                out.append((t, e))
        return out

    async def _heartbeat(self):
        async with httpx.AsyncClient(timeout=10) as c:
            while True:
                try:
                    await c.post(self.base + "/alive", headers={**COOKIE, "X-CVA-Client": self.cid})
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(15)

    async def _fetch_clips(self):
        async with httpx.AsyncClient(timeout=30) as c:
            while True:
                for _t, e in self.ev.events():
                    if e.get("type") == "speech" and e["url"] not in self.fetched:
                        self.fetched.add(e["url"])
                        try:
                            r = await c.get(self.base + e["url"], headers=COOKIE)
                            self.clips.append((time.time(), len(r.content)))
                            self.clip_bytes += len(r.content)
                        except httpx.HTTPError:
                            pass
                await asyncio.sleep(0.05)

    async def ready(self):
        await asyncio.wait_for(self.ev.connected.wait(), 15)

    @property
    def closed(self):
        return self.ev.closed

    async def close(self):
        for t in (self.hb, self.fetcher, self.big_fetcher):
            if t:
                t.cancel()
        await self.ev.close()


async def open_phone(base, audio=True):
    p = Phone(base, audio)
    await p.ready()
    return p


async def one_turn(base, phones, text, timeout=60):
    """Sends `text` from the first phone; waits for turn_done (and the end of the speech) on every one."""
    t0 = time.time()
    await rpc(base, "send_text", text)
    done = await wait_until(lambda: all(any(e.get("type") == "turn_done" for _t, e in p.events(t0))
                                        for p in phones), timeout)
    spoken = "quiet" not in text and "big" not in text
    if spoken:
        await wait_until(lambda: all(any(e.get("type") == "speech_end" for _t, e in p.events(t0))
                                     for p in phones if p.fetcher), timeout)
        await asyncio.sleep(0.5)          # the last clip's fetch
    out = []
    for p in phones:
        evs = p.events(t0)
        td = [t for t, e in evs if e.get("type") == "turn_done"]
        se = [t for t, e in evs if e.get("type") == "speech_end"]
        clips = [(t, n) for t, n in p.clips if t >= t0]
        out.append({"done": done, "turn_done_s": round(td[0] - t0, 2) if td else None,
                    "lat": [(t - e["_t"]) * 1000 for t, e in evs if "_t" in e],
                    "speech_kb": round(sum(n for _t, n in clips) / 1024),
                    "clips": len(clips), "first_clip_s": round(clips[0][0] - t0, 2) if clips else None,
                    "speech_end_s": round(se[0] - t0, 2) if se else None, "events": len(evs)})
    return out


# ---------------------------------------------------------------- tests

async def t_load(base, tag):
    """What opening the page costs: the page, its scripts, the stream's first event and get_state."""
    async with httpx.AsyncClient(timeout=30, headers={"Accept-Encoding": "gzip"}) as c:
        t0 = time.time()
        r = await c.get(base + f"/?token={TOKEN}")
        html_ms = (time.time() - t0) * 1000
        wire = int(r.headers.get("content-length") or len(r.content))
        scripts = re.findall(r'<script src="([^"]+)"', r.text)
        rs = await asyncio.gather(*[c.get(base + "/" + n, headers=COOKIE) for n in scripts])
        wire += sum(int(x.headers.get("content-length") or len(x.content)) for x in rs)
    check(f"[{tag}] page and its {len(scripts)} scripts load", r.status_code == 200 and all(x.status_code == 200 for x in rs),
          [x.status_code for x in rs])
    p = Phone(base, audio=False)
    await p.ready()
    st, state, state_wire = await rpc(base, "get_state")
    ready_ms = (time.time() - t0) * 1000
    await p.close()
    num(f"{tag}.load.html_ms", round(html_ms, 1), "ms")
    num(f"{tag}.load.page_kb_on_wire", round(wire / 1024, 1), "KB (page + scripts, gzipped)")
    num(f"{tag}.load.page_and_state_ms", round(ready_ms, 1), "ms")
    num(f"{tag}.load.state_kb_on_wire", round(state_wire / 1024, 1), "KB (get_state, gzipped)")
    check(f"[{tag}] the stream starts with 'hello' and get_state has the open chat",
          p.ev.items and p.ev.items[0][1] == "hello" and st == 200 and (state or {}).get("chat", {}).get("messages"))


async def t_turn(base, tag, server, nclients=1):
    phones = [await open_phone(base) for _ in range(nclients)]
    await asyncio.sleep(0.3)
    st = server.stats()
    check(f"[{tag}] {nclients} phone(s) connected, speech routed to them", st["events"] == nclients and st["sink_is_phone"], st)
    r = await one_turn(base, phones, "hello first message")
    lat = [x for p in r for x in p["lat"]]
    pre = f"{tag}.turn{'' if nclients == 1 else f'.{nclients}phones'}"
    num(pre + ".event_latency_p50_ms", pct(lat, 50), "ms")
    num(pre + ".event_latency_max_ms", round(max(lat), 1) if lat else None, "ms")
    num(pre + ".turn_done_s", max((p["turn_done_s"] or 999) for p in r), "s")
    num(pre + ".speech_kb_per_phone", r[0]["speech_kb"], "KB")
    num(pre + ".first_clip_s", r[0]["first_clip_s"], "s")
    check(f"[{tag}] every phone got turn_done", all(p["done"] for p in r), r)
    check(f"[{tag}] every phone fetched the speech clips", all(p["clips"] >= 2 for p in r), [p["clips"] for p in r])
    r2 = await one_turn(base, phones, "quiet second message")
    check(f"[{tag}] second message works on the same stream", all(p["done"] for p in r2))
    for p in phones:
        await p.close()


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
        await p.close()
    num(f"{tag}.reconnect.cycles_per_s", round(cycles / (time.time() - t0), 1))
    check(f"[{tag}] {cycles} reconnect cycles all connected", fails == 0, f"{fails} failed")
    t1 = time.monotonic()
    ok = await wait_until(lambda: server.stats()["events"] == 0, 30)
    num(f"{tag}.reconnect.server_cleanup_s", round(time.monotonic() - t1, 1) if ok else ">30", "s")
    st = server.stats()
    check(f"[{tag}] server forgets closed streams", ok, st)
    check(f"[{tag}] the TTS goes back to the Mac when no phone listens", not st["sink_is_phone"], st["sink"])
    # half-open: the phone loses its network (no FIN): the proxy keeps the sockets but forwards nothing
    host, port = base.split("//")[1].rsplit(":", 1)
    px = await Proxy(host, int(port)).start()
    p = await open_phone(f"http://127.0.0.1:{px.port}")
    await asyncio.sleep(0.3)
    px.black = True
    await p.close()
    t2 = time.monotonic()
    ok2 = await wait_until(lambda: server.stats()["events"] == 0, 120)
    num(f"{tag}.reconnect.half_open_cleanup_s", round(time.monotonic() - t2, 1) if ok2 else ">120", "s")
    check(f"[{tag}] server drops a half-open phone (and its speech routing)", ok2 and not server.stats()["sink_is_phone"],
          server.stats())
    px.black = False
    px.kill()
    px.srv.close()


async def t_big(base, tag, server):
    p = await open_phone(base, audio=False)
    r = await one_turn(base, [p], "big reply please")
    big = [(t, e) for t, e in p.events() if e.get("type") == "message"
           and len((e.get("message") or {}).get("text") or "") > 250_000]
    num(f"{tag}.big.reply_delivery_ms", round((big[0][0] - big[0][1]["_t"]) * 1000, 1) if big else None, "ms")
    check(f"[{tag}] a 300 KB reply arrives whole (by URL, gzipped)", bool(big) and r[0]["done"])
    # hands-free voice chat: 5 s of the phone's mic in 200 ms int16 chunks, one POST at a time
    cid = "soakvoice"
    async with httpx.AsyncClient(timeout=10) as c:
        h = {**COOKIE, "X-CVA-Client": cid}
        on = (await c.post(base + "/mic", json={"on": True}, headers=h)).json()
        st0 = server.stats()
        chunk = (np.sin(np.arange(3200) / 7) * 8000).astype("<i2").tobytes()
        lat, codes = [], []
        for _ in range(25):
            t1 = time.time()
            rr = await c.post(base + "/audio/in?fmt=i16", content=chunk, headers=h)
            lat.append((time.time() - t1) * 1000)
            codes.append(rr.status_code)
        await asyncio.sleep(0.5)
        st1 = server.stats()
        off = (await c.post(base + "/mic", json={"on": False}, headers=h)).json()
        st2 = server.stats()
    num(f"{tag}.big.voice_chunk_post_p50_ms", pct(lat, 50), "ms (200 ms of audio, 6.4 KB)")
    num(f"{tag}.big.voice_chunk_post_max_ms", round(max(lat), 1), "ms")
    check(f"[{tag}] voice chat: on, 25 chunks accepted, the Mac's speech path got 5 s, off",
          on.get("on") is True and st0["phone_mic"] and codes == [204] * 25
          and abs(st1.get("remote_audio_s", 0) - st0.get("remote_audio_s", 0) - 5.0) < 0.01
          and off.get("on") is False and not st2["phone_mic"], (on, codes[:3], st1.get("remote_audio_s"), off))
    await p.close()


async def t_pause(base, tag, server, secs=20):
    p = await open_phone(base)
    await asyncio.sleep(0.3)
    server.p.send_signal(signal.SIGSTOP)
    await asyncio.sleep(secs)
    server.p.send_signal(signal.SIGCONT)
    await asyncio.sleep(1)
    check(f"[{tag}] the stream survives a {secs} s server freeze (Mac sleep)", not p.closed, p.ev.error)
    r = await one_turn(base, [p], "hello after sleep", timeout=30)
    check(f"[{tag}] a message after the freeze reaches the phone", r[0]["done"], r[0])
    num(f"{tag}.pause.turn_done_after_freeze_s", r[0]["turn_done_s"], "s")
    await p.close()
    server.p.send_signal(signal.SIGSTOP)
    q = Phone(base, audio=False)
    await asyncio.sleep(5)
    server.p.send_signal(signal.SIGCONT)
    t1 = time.monotonic()
    try:
        await asyncio.wait_for(q.ev.connected.wait(), 15)
        num(f"{tag}.pause.connect_during_freeze_ready_s", round(time.monotonic() - t1, 2), "s after wake")
        check(f"[{tag}] a phone connecting during the freeze gets in after wake", True)
    except asyncio.TimeoutError:
        check(f"[{tag}] a phone connecting during the freeze gets in after wake", False, q.ev.error)
    await q.close()


async def t_throttle(base, tag, server, kbps=800, delay_ms=80, stall=0.1):
    host, port = base.split("//")[1].rsplit(":", 1)
    px = await Proxy(host, int(port), kbps=kbps, delay_ms=delay_ms, stall=stall).start()
    pbase = f"http://127.0.0.1:{px.port}"
    try:
        t0 = time.time()
        async with httpx.AsyncClient(timeout=120, headers={"Accept-Encoding": "gzip", **COOKIE}) as c:
            r = await c.get(pbase + "/")
            await asyncio.gather(*[c.get(pbase + "/" + n) for n in re.findall(r'<script src="([^"]+)"', r.text)])
        p = await open_phone(pbase)
        await rpc(pbase, "get_state", timeout=120)
        num(f"{tag}.throttle.page_plus_state_s", round(time.time() - t0, 2), f"s ({kbps} kbit/s, {delay_ms} ms)")
        r = await one_turn(pbase, [p], "hello over a slow link", timeout=120)
        lat = r[0]["lat"]
        num(f"{tag}.throttle.event_latency_p50_ms", pct(lat, 50), "ms")
        num(f"{tag}.throttle.event_latency_max_ms", round(max(lat), 1) if lat else None, "ms")
        num(f"{tag}.throttle.turn_done_s", r[0]["turn_done_s"], "s")
        num(f"{tag}.throttle.first_clip_s", r[0]["first_clip_s"], "s")
        num(f"{tag}.throttle.speech_kb", r[0]["speech_kb"], "KB")
        check(f"[{tag}] slow link: the turn completes and the speech arrives", r[0]["done"] and r[0]["clips"] >= 2, r[0])
        await p.close()
    finally:
        px.kill()
        px.srv.close()


async def t_authfail(base, tag, server):
    for word in ("authfail", "authraw"):        # result + exit (the real CLI), and the exit alone
        p = await open_phone(base, audio=False)
        t0 = time.time()
        await rpc(base, "send_text", f"{word} hello")
        await wait_until(lambda: any(e.get("type") == "message" and (e.get("message") or {}).get("kind") == "error"
                                     for _t, e in p.events(t0)), 30)
        await wait_until(lambda: not server.stats()["busy"], 30)
        await asyncio.sleep(3)
        errs = [(round(t - t0, 1), (e["message"].get("text") or "")) for t, e in p.events(t0)
                if e.get("type") == "message" and e["message"].get("kind") in ("error", "note")]
        num(f"{tag}.{word}.first_error_s", errs[0][0] if errs else None, "s")
        num(f"{tag}.{word}.error_messages", len(errs))
        check(f"[{tag}.{word}] expired login: one clear error on the phone",
              len(errs) == 1 and "claude auth login" in errs[0][1], [x[1][:120] for x in errs])
        check(f"[{tag}.{word}] expired login: the chat is not left busy", not server.stats()["busy"])
        await p.close()


async def t_long(base, tag, server, minutes):
    p = await open_phone(base)
    t0 = time.monotonic()
    turns, failed = 0, 0
    while time.monotonic() - t0 < minutes * 60:
        await asyncio.sleep(30)
        r = await one_turn(base, [p], ("hello" if turns % 3 == 0 else "quiet") + f" long {turns}", timeout=60)
        turns += 1
        failed += 0 if r[0]["done"] else 1
        if p.closed:
            break
    times = [t for t, *_ in p.ev.items]
    gaps = [b - a for a, b in zip(times, times[1:])]
    num(f"{tag}.long.minutes", round((time.monotonic() - t0) / 60, 1))
    num(f"{tag}.long.turns", turns)
    num(f"{tag}.long.max_silence_s", round(max(gaps), 1) if gaps else None, "s")
    check(f"[{tag}] long stream stays open", not p.closed, p.ev.error)
    check(f"[{tag}] every turn on the long stream arrived", failed == 0, f"{failed}/{turns} failed")
    st = server.stats()
    num(f"{tag}.long.server_threads", st["threads"])
    num(f"{tag}.long.server_fds", st["fds"])
    await p.close()


TESTS = ["load", "turn", "multi", "reconnect", "big", "pause", "throttle", "authfail"]


async def run(args):
    hosts = [h for h in args.hosts.split(",") if h]
    names = args.tests or TESTS
    # speech at a normal level so clip sizes are realistic: this client only counts bytes, nothing plays
    server = Server(args.port, hosts, ["--chat-kb", str(args.chat_kb), "--amplitude", "0.2"])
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
