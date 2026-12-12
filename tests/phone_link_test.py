"""Phone connectivity (2026-12 redesign): logging, Tailscale address choice, half-open phones, event
replay / snapshot on reconnect, POST retries, compression, the expired-login message and the phone
page's mobile basics. Fast, offline, no phone/mic/speakers (CI-safe). Measurements: phone_soak.py.

  .venv/bin/python tests/phone_link_test.py [group ...]
"""

import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phone_test import SSE, TOKEN, FakeApi, FakeEngine, post, req, wait_for  # noqa: E402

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


def start():
    eng = FakeEngine()
    srv = PhoneServer(FakeApi(), eng)
    assert srv.start(0)
    return eng, srv


def logs(sub):
    return [m for m in LOG if sub in m]


class RawStream:
    """A GET on /events that reads only when told to (a phone that stopped reading)."""

    def __init__(self, port, path, rcvbuf=None, headers=""):
        self.s = socket.socket()
        if rcvbuf:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.s.connect(("127.0.0.1", port))
        self.s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {COOKIE}\r\n{headers}\r\n".encode())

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


def parse_sse(raw: bytes):
    out = []
    for block in raw.decode(errors="replace").split("\n\n"):
        item = {"event": "message"}
        for line in block.split("\n"):
            line = line.strip("\r")
            m = re.search(r"(id|event|data): (.*)$", line)
            if m:
                item[m.group(1)] = m.group(2)
        if "data" in item:
            out.append(item)
    return out


def t_logging():
    eng, srv = start()
    try:
        port = srv.port
        LOG.clear()
        for _ in range(3):
            req(port, "GET", "/", headers={})
        check("refused requests are logged once a minute per address",
              len(logs("refused GET /")) == 1, logs("refused"))
        ev = SSE(port, "/events?cid=L", COOKIE)
        check("stream open is logged (with how the page was brought up to date)",
              wait_for(lambda: logs("+ events from 127.0.0.1, snapshot")), LOG[-3:])
        ev.close()
        check("stream close is logged with how long it lasted and why",
              wait_for(lambda: logs("- events from 127.0.0.1 after")), LOG[-3:])

        def slow(text, images=None):
            time.sleep(1.2)
        eng.send_text = slow
        post(port, "/send", {"text": "x"}, COOKIE)
        check("slow work on the Mac is logged", wait_for(lambda: logs("send took 1.")), LOG[-3:])

        def boom(text, images=None):
            raise RuntimeError("kaput")
        eng.send_text = boom
        ev = SSE(port, "/events?cid=L2", COOKIE)
        post(port, "/send", {"text": "y"}, COOKIE)
        check("failed work is logged", wait_for(lambda: logs("send failed: RuntimeError: kaput")), LOG[-3:])
        check("... and shown on the phone", bool(ev.wait_ev(lambda e: e["type"] == "error" and "kaput" in e["text"])))
        ev.close()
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
    srv = PhoneServer(FakeApi(), eng)
    srv.ts_ip, srv._ts_all = "100.77.127.121", ["100.94.20.40", "100.77.127.121"]
    note = srv.info()["note"] or ""
    check("Settings warns when two Tailscale clients run", "Two Tailscale clients" in note and "100.77.127.121" in note,
          note)
    srv._ts_all = ["100.77.127.121"]
    check("no warning with one", "Two Tailscale" not in (srv.info()["note"] or ""))


def t_halfopen():
    eng, srv = start()
    old = web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S
    web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S = 2.0, 2.0
    srv.KEEPALIVE = 0.5
    port = srv.port
    try:
        a = SSE(port, "/events?cid=pageA", COOKIE)
        check("stream with a page id opens", wait_for(lambda: len(srv._streams) == 1))
        b = SSE(port, "/events?cid=pageA", COOKIE)
        check("a newer stream from the same page replaces the old one at once",
              wait_for(lambda: len(srv._streams) == 1 and logs("(replaces a stale one)")), LOG[-2:])
        check("idle streams get ping events (visible to the page's watchdog)", bool(b.wait(lambda i: i[0] == "ping", 3)))
        a.close()
        b.close()
        wait_for(lambda: not srv._streams)

        # a phone that vanished: it stops reading and sends no heartbeats
        LOG.clear()
        ev = RawStream(port, "/events?cid=gone&audio=1")
        check("its stream opens with audio on (speech goes to the phone)",
              wait_for(lambda: len(srv._streams) == 1 and os.path.exists(eng.sink_file)))
        t0 = time.monotonic()
        dropped = wait_for(lambda: not srv._streams, 10)
        check("the stream of a page without heartbeats is dropped", dropped, f"{time.monotonic() - t0:.1f} s; {LOG[-3:]}")
        check("... logged with the reason", bool(logs("no heartbeat for")), LOG[-3:])
        check("... and speech goes back to the Mac", wait_for(lambda: not os.path.exists(eng.sink_file)))
        ev.close()

        live = SSE(port, "/events?cid=live", COOKIE)
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                req(port, "POST", "/alive", "", {"Cookie": COOKIE, "X-CVA-Client": "live"})
                time.sleep(0.3)
        threading.Thread(target=beat, daemon=True).start()
        time.sleep(4)
        check("a page that sends heartbeats keeps its stream", len(srv._streams) == 1)
        stop.set()
        live.close()
        wait_for(lambda: not srv._streams)

        LOG.clear()
        st = RawStream(port, "/events", rcvbuf=4096)
        wait_for(lambda: len(srv._streams) == 1)
        for _ in range(60):
            srv._emit({"type": "toast", "text": "y" * 100_000})
        check("a stream whose writes are stuck is dropped", wait_for(lambda: not srv._streams, 20), LOG[-3:])
        check("... with the reason in the log", bool(logs("writes stuck")), LOG[-3:])
        st.close()
    finally:
        web_server.HEARTBEAT_DEAD_S, web_server.WRITE_STALL_S = old
        srv.stop()


def t_replay():
    eng, srv = start()
    port = srv.port
    try:
        a = RawStream(port, "/events?cid=r1")
        wait_for(lambda: len(srv._streams) == 1)

        def msg(i):
            return {"type": "message", "chat_id": "c1", "index": i,
                    "message": {"role": "assistant", "kind": "text", "text": f"m{i}"}}
        for i in range(10, 13):
            srv.broadcast(msg(i))
        got = parse_sse(a.read_some(0.5))
        check("a new page gets the snapshot first, then events", got and json.loads(got[0]["data"])["type"] == "snapshot"
              and [json.loads(x["data"])["m"]["i"] for x in got[1:]] == [10, 11, 12], [x.get("data", "")[:40] for x in got])
        check("every event has an id", all("id" in x for x in got))
        last = got[-2]["id"]                                   # it saw 10 and 11
        a.close()
        wait_for(lambda: not srv._streams)
        for i in range(13, 15):                                # missed while the phone was away
            srv.broadcast(msg(i))
        LOG.clear()
        b = RawStream(port, "/events?cid=r1", headers=f"Last-Event-ID: {last}\r\n")
        got = parse_sse(b.read_some(0.5))
        check("a reconnecting page (Last-Event-ID) gets only what it missed, no snapshot",
              [json.loads(x["data"]).get("m", {}).get("i") for x in got] == [12, 13, 14], [x["data"][:40] for x in got])
        check("... logged as a replay", bool(logs("replayed 3")), LOG[-2:])
        b.close()
        c = RawStream(port, f"/events?cid=r1&last={last}")
        got = parse_sse(c.read_some(0.5))
        check("?last= works when the page reopens the stream itself",
              [json.loads(x["data"]).get("m", {}).get("i") for x in got] == [12, 13, 14])
        c.close()
        d = RawStream(port, "/events?cid=r2", headers="Last-Event-ID: ffffff-3\r\n")
        got = parse_sse(d.read_some(0.5))
        check("an id from another server run -> a fresh snapshot", got and json.loads(got[0]["data"])["type"] == "snapshot")
        d.close()
        old = web_server.RING_EVENTS
        web_server.RING_EVENTS = 5
        try:
            for i in range(20, 30):
                srv.broadcast(msg(i))
            e = RawStream(port, "/events?cid=r3", headers=f"Last-Event-ID: {last}\r\n")
            got = parse_sse(e.read_some(0.5))
            check("a gap older than the ring -> a fresh snapshot (not the whole history)",
                  got and json.loads(got[0]["data"])["type"] == "snapshot" and len(got) == 1)
            e.close()
        finally:
            web_server.RING_EVENTS = old
        eng.chat["messages"] = [{"role": "user", "kind": "text", "text": f"q{i}"} for i in range(500)]
        snap = srv.snapshot()
        check("a snapshot holds only the last messages of the open chat",
              len(snap["messages"]) == web_server.SNAPSHOT_MESSAGES and snap["earlier"] == 500 - web_server.SNAPSHOT_MESSAGES
              and snap["messages"][-1]["i"] == 499)
        srv.broadcast({"type": "chat", "chat": eng.chat})
        check("switching chats sends a snapshot, not the full chat",
              json.loads(srv._ring[-1][1].split("data: ", 1)[1])["type"] == "snapshot")
    finally:
        srv.stop()


def t_retry():
    eng, srv = start()
    try:
        for _ in range(3):
            post(srv.port, "/send", {"text": "hi", "rid": "page1-7"}, COOKIE)
        wait_for(lambda: eng.calls, 2)
        time.sleep(0.3)
        check("a retried POST (same request id) runs once", eng.calls.count(("send", "hi")) == 1, eng.calls)
        check("... and the retry is logged", bool(logs("/send retried by the phone")))
        post(srv.port, "/send", {"text": "again", "rid": "page1-8"}, COOKIE)
        post(srv.port, "/send", {"text": "again"}, COOKIE)
        check("a new request id (or none) runs again", wait_for(lambda: eng.calls.count(("send", "again")) == 2))
    finally:
        srv.stop()


def t_gzip():
    import gzip
    import http.client
    eng, srv = start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        c.request("GET", "/", headers={"Cookie": COOKIE, "Accept-Encoding": "gzip"})
        r = c.getresponse()
        raw = r.read()
        check("the page is gzipped", r.getheader("Content-Encoding") == "gzip" and b"EventSource" in gzip.decompress(raw),
              f"{len(raw)} bytes on the wire")
        c.close()
        ev = RawStream(srv.port, "/events", headers="Accept-Encoding: gzip\r\n")
        head = ev.read_some(0.5)
        check("the event stream is not gzipped (every event must flush)", b"Content-Encoding" not in head
              and b"text/event-stream" in head)
        ev.close()
        check("keep-alive lasts longer than Safari's idle reuse (75 s)", srv.server.config.timeout_keep_alive == 75)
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
    html = (Path(web_server.UI_DIR) / "phone.html").read_text()
    for what, pat in [("viewport-fit=cover", "viewport-fit=cover"), ("safe-area insets", "safe-area-inset-bottom"),
                      ("composer above the keyboard (visualViewport)", "visualViewport"),
                      ("16 px input (no iOS zoom on focus)", "#input { flex: 1; min-width: 0; font-size: 16px"),
                      ("44 px tap targets", "min-width: 44px; height: 44px"),
                      ("light/dark from the system", "prefers-color-scheme: dark"),
                      ("home-screen meta", "apple-mobile-web-app-capable"), ("theme-color", 'name="theme-color"'),
                      ("code blocks scroll in their box", "overflow-x: auto"), ("new-messages pill", 'id="pill"'),
                      ("connection state", 'data-s="reconnecting"'), ("one EventSource", "new EventSource(`/events"),
                      ("watchdog on visibility/bfcache/online", '"pageshow"'), ("test mute switch", 'Q.get("mute")')]:
        check(f"phone page: {what}", pat in html)
    check("phone page: no framework, external scripts or styles", not re.search(r'<script[^>]+src=|<link[^>]+stylesheet', html))
    check("phone page: small", len(html) < 40_000, f"{len(html)} bytes")


GROUPS = {"page": t_page, "auth": t_auth, "retry": t_retry, "gzip": t_gzip, "logging": t_logging,
          "tailscale": t_tailscale, "halfopen": t_halfopen, "replay": t_replay}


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
