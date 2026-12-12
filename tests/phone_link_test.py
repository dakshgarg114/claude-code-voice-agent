"""Phone connectivity fixes (2026-12): logging, stream recovery, speech on slow links, compression,
retries. Fast, offline, no phone/mic/speakers (CI-safe). The long measurements are in phone_soak.py.

  .venv/bin/python tests/phone_link_test.py [group ...]
"""

import os
import re
import sys
import time
from pathlib import Path
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phone_test import SSE, TOKEN, FakeApi, FakeEngine, req  # noqa: E402

import web_server  # noqa: E402
from web_server import PhoneServer  # noqa: E402

RESULTS = []
LOG = []
_real_log = web_server._log


def _capture(msg):
    LOG.append(msg)
    _real_log(msg)


web_server._log = _capture
COOKIE = f"va_phone={TOKEN}"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def wait_for(cond, timeout=5.0):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def start():
    eng = FakeEngine()
    srv = PhoneServer(FakeApi(eng), eng)
    assert srv.start(0)
    return eng, srv


def logs(sub):
    return [m for m in LOG if sub in m]


def t_logging():
    eng, srv = start()
    try:
        port = srv.port
        LOG.clear()
        for _ in range(3):
            req(port, "GET", "/", headers={})
        check("refused requests are logged once a minute per address",
              len(logs("refused GET /")) == 1, logs("refused"))
        ev = SSE(port, "/events", COOKIE)
        check("stream open is logged", wait_for(lambda: logs("+ events stream from 127.0.0.1")), LOG[-3:])
        ev.close()
        check("stream close is logged with how long it lasted",
              wait_for(lambda: logs("- events stream from 127.0.0.1")), LOG[-3:])

        def slow():
            time.sleep(1.2)
            return {}
        srv.api.get_state = slow
        req(port, "POST", "/rpc", '{"method": "get_state", "args": []}',
            {"Content-Type": "application/json", "Cookie": COOKIE})
        check("slow requests are logged", bool(logs("rpc get_state took")) and bool(logs("slow request: POST /rpc")),
              LOG[-3:])

        def boom():
            raise RuntimeError("kaput")
        srv.api.get_state = boom
        req(port, "POST", "/rpc", '{"method": "get_state", "args": []}',
            {"Content-Type": "application/json", "Cookie": COOKIE})
        check("rpc exceptions are logged", bool(logs("rpc get_state failed: RuntimeError: kaput")), LOG[-3:])
    finally:
        srv.stop()


def t_tailscale():
    import tailscale
    route = "   route to: 100.100.100.100\ndestination: 100.64.0.0\n  interface: utun5\n      flags: <UP,DONE>\n"
    utun5 = "utun5: flags=8051<UP,POINTOPOINT,RUNNING> mtu 1280\n\tinet 100.77.127.121 --> 100.77.127.121 netmask 0xffffffff\n"
    check("routed_ip: the address on the interface tailnet traffic leaves through",
          tailscale.routed_ip(route, utun5) == "100.77.127.121")
    check("routed_ip: None when the route isn't through Tailscale",
          tailscale.routed_ip("  interface: en0\n", "en0: flags\n\tinet 192.168.1.78 netmask\n") is None)
    both = ("utun0: flags\n\tinet 100.94.20.40 --> 100.94.20.40\nen0: flags\n\tinet 192.168.1.78\n" + utun5)
    check("all_ips lists every Tailscale address", tailscale.all_ips(both) == ["100.94.20.40", "100.77.127.121"])
    eng = FakeEngine()
    eng.settings["phone_network"] = "tailscale"
    srv = PhoneServer(FakeApi(eng), eng)
    srv.ts_ip, srv._ts_all = "100.77.127.121", ["100.94.20.40", "100.77.127.121"]
    note = srv.info()["note"] or ""
    check("Settings warns when two Tailscale clients run", "Two Tailscale clients" in note and "100.77.127.121" in note,
          note)
    srv._ts_all = ["100.77.127.121"]
    check("no warning with one", "Two Tailscale" not in (srv.info()["note"] or ""))


class RawStream:
    """A GET on a stream that reads only when told to (a phone that stopped reading)."""

    def __init__(self, port, path, rcvbuf=None):
        import socket
        self.s = socket.socket()
        if rcvbuf:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.s.connect(("127.0.0.1", port))
        self.s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {COOKIE}\r\n\r\n".encode())

    def read_some(self, t=1.0):
        self.s.settimeout(t)
        buf = b""
        try:
            while True:
                b = self.s.recv(65536)
                if not b:
                    break
                buf += b
        except OSError:
            pass
        return buf

    def close(self):
        self.s.close()


def t_halfopen():
    import threading
    eng, srv = start()
    old = web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S
    web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S = 2.0, 2.0
    srv.KEEPALIVE = 0.5
    port = srv.port
    try:
        a = SSE(port, "/events?cid=pageA", COOKIE)
        check("stream with a page id opens", wait_for(lambda: len(srv._events) == 1))
        b = SSE(port, "/events?cid=pageA", COOKIE)
        check("a newer stream from the same page replaces the old one at once",
              wait_for(lambda: len(srv._events) == 1 and logs("(replaces a stale one)")), LOG[-2:])
        check("the replaced stream is closed", wait_for(lambda: logs("replaced by a newer stream")))
        check("idle streams get ping events", bool(b.wait(lambda i: i[0] == "ping", 3)))
        a.close()
        b.close()
        wait_for(lambda: not srv._events)

        # a phone that vanished: it stops reading and sends no heartbeats
        LOG.clear()
        ev = RawStream(port, "/events?cid=gone")
        au = RawStream(port, "/audio/out?cid=gone")
        check("its streams open (speech goes to the phone)",
              wait_for(lambda: len(srv._events) == 1 and len(srv._audio) == 1) and os.path.exists(eng.sink_file))
        t0 = time.monotonic()
        dropped = wait_for(lambda: not srv._events and not srv._audio, 10)
        check("streams of a page without heartbeats are dropped", dropped,
              f"{time.monotonic() - t0:.1f} s; {LOG[-3:]}")
        check("... and logged with the reason", bool(logs("no heartbeat for")), LOG[-3:])
        check("... and speech goes back to the Mac", wait_for(lambda: not os.path.exists(eng.sink_file)))
        ev.close()
        au.close()

        # a page that keeps sending heartbeats keeps its streams, even when idle
        live = SSE(port, "/events?cid=live", COOKIE)
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                req(port, "POST", "/alive", "", {"Cookie": COOKIE, "X-CVA-Client": "live"})
                time.sleep(0.3)
        threading.Thread(target=beat, daemon=True).start()
        time.sleep(4)
        check("a page that sends heartbeats keeps its stream", len(srv._events) == 1)
        stop.set()
        live.close()
        wait_for(lambda: not srv._events)

        # an old page (no id) that stops reading while big events pile up: writes stall -> dropped
        LOG.clear()
        st = RawStream(port, "/events", rcvbuf=4096)
        wait_for(lambda: len(srv._events) == 1)
        for _ in range(60):
            srv.broadcast({"type": "message", "text": "x" * 100_000})
        check("a stream whose writes are stuck is dropped",
              wait_for(lambda: not srv._events, 20), LOG[-3:])
        check("... with the reason in the log", bool(logs("writes stuck")), LOG[-3:])
        st.close()
    finally:
        web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S = old
        srv.stop()


def parse_sse(raw: bytes):
    out = []
    for block in raw.decode(errors="replace").split("\n\n"):
        item = {"event": "message"}
        for line in block.split("\n"):
            if line.startswith("id: "):
                item["id"] = line[4:]
            elif line.startswith("event: "):
                item["event"] = line[7:]
            elif line.startswith("data: "):
                item["data"] = line[6:]
        if "data" in item:
            out.append(item)
    return out


def t_replay():
    eng, srv = start()
    port = srv.port
    try:
        a = RawStream(port, "/events?cid=r1")
        wait_for(lambda: len(srv._events) == 1)
        for i in range(3):
            srv.broadcast({"type": "message", "n": i})
        srv.broadcast({"type": "level", "value": 0.3})
        got = [x for x in parse_sse(a.read_some(0.5)) if x["event"] == "message"]
        check("events carry ids", len(got) == 4 and all("id" in x for x in got[:3]), got)
        check("mic levels carry no id", "id" not in got[3], got[3:])
        last = got[2]["id"]
        a.close()
        wait_for(lambda: not srv._events)
        for i in range(3, 5):                       # missed while the phone was away
            srv.broadcast({"type": "message", "n": i})
        LOG.clear()
        b = RawStream(port, f"/events?cid=r1&last={last}")
        got = [x for x in parse_sse(b.read_some(0.5)) if x["event"] == "message"]
        check("a reconnecting page gets exactly what it missed, in order",
              [__import__("json").loads(x["data"])["n"] for x in got] == [3, 4], got)
        check("... logged as a replay", bool(logs("replayed 2")), LOG[-2:])
        b.close()

        import socket
        c = socket.create_connection(("127.0.0.1", port))
        c.sendall((f"GET /events?cid=r1&last={last} HTTP/1.1\r\nHost: x\r\nCookie: {COOKIE}\r\n"
                   f"Last-Event-ID: {got[0]['id']}\r\n\r\n").encode())
        c.settimeout(0.5)
        raw = b""
        try:
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    break
                raw += chunk
        except OSError:
            pass
        c.close()
        got2 = [__import__("json").loads(x["data"])["n"] for x in parse_sse(raw) if x["event"] == "message"]
        check("the browser's Last-Event-ID wins over ?last=", got2 == [4], got2)

        d = RawStream(port, "/events?cid=r2&last=ffffff-3")
        items = parse_sse(d.read_some(0.5))
        check("an id from another server run -> resync", any(x["event"] == "resync" for x in items), items)
        d.close()

        old = web_server.RING_EVENTS
        web_server.RING_EVENTS = 5
        try:
            for i in range(10):
                srv.broadcast({"type": "message", "n": 100 + i})
            e = RawStream(port, f"/events?cid=r3&last={last}")
            items = parse_sse(e.read_some(0.5))
            check("a gap older than the ring -> resync", items and items[0]["event"] == "resync", items[:2])
            e.close()
        finally:
            web_server.RING_EVENTS = old
    finally:
        srv.stop()


def t_audio():
    import threading

    import numpy as np
    from remote_sink import RemoteSink
    from web_server import ulaw_decode, ulaw_encode
    t = np.arange(24000) / 24000
    x = (0.3 * np.sin(2 * np.pi * 220 * t) + 0.01 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
    y = ulaw_decode(ulaw_encode(x))
    snr = 10 * np.log10(np.sum(x ** 2) / np.sum((x - y) ** 2))
    check("mu-law: half the bytes of int16, speech-grade SNR (> 30 dB)", len(ulaw_encode(x)) == len(x) and snr > 30,
          f"{snr:.1f} dB")
    check("mu-law: silence stays silent", np.max(np.abs(ulaw_decode(ulaw_encode(np.zeros(100, np.float32))))) < 1e-3)

    eng, srv = start()
    old = web_server.AUDIO_LEAD_S
    web_server.AUDIO_LEAD_S = 0.5
    port = srv.port
    try:
        st = RawStream(port, "/audio/out?cid=sp")
        wait_for(lambda: len(srv._audio) == 1)
        arrivals = []
        stop = threading.Event()

        def reader():
            st.s.settimeout(0.2)
            buf = b""
            while not stop.is_set():
                try:
                    b = st.s.recv(65536)
                except OSError:
                    continue
                if not b:
                    return
                buf += b
                while b"\n\n" in buf:
                    block, buf = buf.split(b"\n\n", 1)
                    m = re.search(rb"event: (\w+)", block)
                    if m:
                        arrivals.append((time.monotonic(), m.group(1).decode()))
        threading.Thread(target=reader, daemon=True).start()
        sink = RemoteSink(eng.sink_file)
        chunk = np.zeros(12000, np.float32) + 0.1          # 0.5 s
        t0 = time.monotonic()
        for _ in range(8):                                  # 4 s of speech in one burst
            sink.send(chunk)
        sink.end()
        wait_for(lambda: any(k == "end" for _, k in arrivals), 10)
        ul = [a for a, k in arrivals if k == "ulaw"]
        spread = ul[-1] - t0 if ul else 0
        check("speech made in a burst is paced: sent at most the lead ahead of playback",
              len(ul) == 8 and 3.0 < spread < 4.2, f"8 chunks over {spread:.2f} s")
        check("... and the first chunk goes out at once", ul and ul[0] - t0 < 0.3)

        arrivals.clear()
        t1 = time.monotonic()
        for _ in range(16):                                 # 8 s more, then the user interrupts
            sink.send(chunk)
        time.sleep(0.3)
        sink.stop()
        wait_for(lambda: any(k == "stop" for _, k in arrivals), 5)
        ts = [a for a, k in arrivals if k == "stop"]
        after = [k for a, k in arrivals if ts and a > ts[0]]
        check("stop reaches the phone at once and drops the queued speech",
              ts and ts[0] - t1 < 1.0 and "ulaw" not in after and len([1 for _, k in arrivals if k == "ulaw"]) < 6,
              f"stop after {ts[0] - t1:.2f} s; {len(arrivals)} items" if ts else arrivals)
        stop.set()
        sink.close()
        st.close()
    finally:
        web_server.AUDIO_LEAD_S = old
        srv.stop()


def t_gzip():
    import gzip
    import http.client
    import json as _json
    eng, srv = start()
    big = {"chat": {"messages": [{"text": "hello world " * 50} for _ in range(500)]}}
    srv.api.get_state = lambda: big
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        body = '{"method": "get_state", "args": []}'
        c.request("POST", "/rpc", body, {"Content-Type": "application/json", "Cookie": COOKIE, "Accept-Encoding": "gzip"})
        r = c.getresponse()
        raw = r.read()
        ok = r.getheader("Content-Encoding") == "gzip" and _json.loads(gzip.decompress(raw))["result"] == big
        check("rpc answers are gzipped", ok, f"{len(raw)} bytes on the wire")
        c.request("GET", "/bridge.js", headers={"Cookie": COOKIE, "Accept-Encoding": "gzip"})
        r = c.getresponse()
        r.read()
        check("scripts are gzipped", r.getheader("Content-Encoding") == "gzip")
        c.close()
        ev = RawStream(srv.port, "/events")
        head = ev.read_some(0.5)
        check("event streams are not gzipped (they must flush every event)", b"Content-Encoding" not in head
              and b"text/event-stream" in head)
        ev.close()
        check("keep-alive lasts longer than Safari's idle reuse (75 s)", srv.server.config.timeout_keep_alive == 75)
    finally:
        srv.stop()


def t_retry():
    import json as _json
    import threading
    eng, srv = start()
    sent = []

    def send_text(text, images=None):
        time.sleep(0.5)
        sent.append(text)
    srv.api.send_text = send_text
    try:
        body = _json.dumps({"method": "send_text", "args": ["hi"], "rid": "page1-7"})
        hdr = {"Content-Type": "application/json", "Cookie": COOKIE}
        out = []
        th = [threading.Thread(target=lambda: out.append(req(srv.port, "POST", "/rpc", body, hdr)[0].status))
              for _ in range(2)]
        th[0].start()
        time.sleep(0.1)          # the retry arrives while the first try is still running
        th[1].start()
        for t in th:
            t.join()
        r, _ = req(srv.port, "POST", "/rpc", body, hdr)    # ... and once more after it finished
        check("a retried call (same request id) runs once", sent == ["hi"] and out == [200, 200] and r.status == 200,
              (sent, out, r.status))
        check("... and the retry is logged", bool(logs("rpc send_text retried by the phone")))
        req(srv.port, "POST", "/rpc", _json.dumps({"method": "send_text", "args": ["again"], "rid": "page1-8"}), hdr)
        req(srv.port, "POST", "/rpc", _json.dumps({"method": "send_text", "args": ["again"]}), hdr)
        check("a new request id (or none) runs again", sent == ["hi", "again", "again"], sent)
    finally:
        srv.stop()


def t_mic():
    import numpy as np
    eng, srv = start()
    try:
        x = (np.sin(np.arange(3200) / 7) * 0.4).astype(np.float32)
        i16 = (x * 32767).astype("<i2").tobytes()
        r, _ = req(srv.port, "POST", "/audio/in?fmt=i16", i16, {"Cookie": COOKIE})
        check("phone mic as int16 (half the bytes) reaches the engine",
              r.status == 200 and len(eng.fed) == 1 and np.allclose(eng.fed[0], x, atol=1e-3))
        r, _ = req(srv.port, "POST", "/audio/in?fmt=i16", i16[:-1], {"Cookie": COOKIE})
        check("an odd-sized int16 body is refused", r.status == 400)
        r, _ = req(srv.port, "POST", "/audio/in", x.tobytes(), {"Cookie": COOKIE})
        check("float32 (older pages) still works", r.status == 200 and len(eng.fed) == 2)
    finally:
        srv.stop()


def t_auth():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))    # voice_agent.py
    import engine
    for text in ["Claude Code returned an error result: Failed to authenticate: this login reached its time limit and "
                 "cannot be renewed. Run `claude auth login` to sign in again",
                 "Invalid API key · Please run /login", "OAuth token has expired"]:
        check(f"login error recognised: {text[:40]}…", engine.is_auth_error(text))
    for text in ["Claude AI usage limit reached|1764000000", "You've hit your limit · resets 7pm",
                 "Command failed with exit code 1", "API Error: 529 overloaded", ""]:
        check(f"not a login error: {text[:40] or '(empty)'}", not engine.is_auth_error(text))
    check("the message says what to do", "claude auth login" in engine.AUTH_HELP)


def t_page():
    eng, srv = start()
    try:
        r, body = req(srv.port, "GET", "/sw.js", headers={"Cookie": COOKIE})
        check("service worker has no fetch handler (requests don't wait for it)",
              r.status == 200 and b"'fetch'" not in body and b"install" in body)
    finally:
        srv.stop()
    js = (Path(web_server.UI_DIR) / "phone_bridge.js").read_text()
    check("bridge resumes an interrupted AudioContext", 'ctx.state !== "running"' in js)
    check("bridge watches visibility, bfcache and 'online'",
          all(k in js for k in ('"visibilitychange"', '"pageshow"', '"online"')))


GROUPS = {"page": t_page, "auth": t_auth, "mic": t_mic, "retry": t_retry, "gzip": t_gzip, "logging": t_logging, "tailscale": t_tailscale, "halfopen": t_halfopen, "replay": t_replay,
          "audio": t_audio}


def main():
    names = sys.argv[1:] or list(GROUPS)
    for n in names:
        print(f"== {n}", flush=True)
        GROUPS[n]()
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
