"""Phone connectivity (2026-12; 11.1a full UI on the phone): logging, Tailscale address choice, half-open
phones, event replay / resync on reconnect, /rpc retries, compression, the expired-login message, the
phone changing its own phone settings (restart after the answer), and the mobile basics of the shared UI
and phone_bridge.js. Fast, offline, no phone/mic/speakers (CI-safe). Measurements: phone_soak.py.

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
              wait_for(lambda: logs("+ events from 127.0.0.1, new page")), LOG[-3:])
        ev.close()
        check("stream close is logged with how long it lasted and why",
              wait_for(lambda: logs("- events from 127.0.0.1 after")), LOG[-3:])

        def slow(text, images=None):
            time.sleep(1.2)
        srv.api.send_text = slow
        post(port, "/rpc", {"method": "send_text", "args": ["x"]}, COOKIE)
        check("slow work on the Mac is logged", wait_for(lambda: logs("rpc send_text took 1.")), LOG[-3:])

        def boom(text, images=None):
            raise RuntimeError("kaput")
        srv.api.send_text = boom
        st, data = post(port, "/rpc", {"method": "send_text", "args": ["y"]}, COOKIE)
        check("failed work is logged", wait_for(lambda: logs("rpc send_text failed: RuntimeError: kaput")), LOG[-3:])
        check("... and the phone gets the error", st == 500 and b"kaput" in data)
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
        check("a new page gets 'hello' (with the start id), then events",
              got and got[0]["event"] == "hello" and "id" in got[0]
              and [json.loads(x["data"])["index"] for x in got[1:]] == [10, 11, 12], [x.get("data", "")[:40] for x in got])
        check("every event has an id", all("id" in x for x in got))
        last = got[-2]["id"]                                   # it saw 10 and 11
        a.close()
        wait_for(lambda: not srv._streams)
        for i in range(13, 15):                                # missed while the phone was away
            srv.broadcast(msg(i))
        LOG.clear()
        b = RawStream(port, "/events?cid=r1", headers=f"Last-Event-ID: {last}\r\n")
        got = parse_sse(b.read_some(0.5))
        check("a reconnecting page (Last-Event-ID) gets only what it missed",
              [json.loads(x["data"]).get("index") for x in got] == [12, 13, 14], [x["data"][:40] for x in got])
        check("... logged as a replay", bool(logs("replayed 3")), LOG[-2:])
        b.close()
        c = RawStream(port, f"/events?cid=r1&last={last}")
        got = parse_sse(c.read_some(0.5))
        check("?last= works when the page reopens the stream itself",
              [json.loads(x["data"]).get("index") for x in got] == [12, 13, 14])
        c.close()
        d = RawStream(port, "/events?cid=r2", headers="Last-Event-ID: ffffff-3\r\n")
        got = parse_sse(d.read_some(0.5))
        check("an id from another server run (the Mac app restarted) -> resync (reload the state), with an id",
              got and got[0]["event"] == "resync" and got[0].get("id", "").startswith(srv._boot))
        d.close()
        old = web_server.RING_EVENTS
        web_server.RING_EVENTS = 5
        try:
            for i in range(20, 30):
                srv.broadcast(msg(i))
            e = RawStream(port, "/events?cid=r3", headers=f"Last-Event-ID: {last}\r\n")
            got = parse_sse(e.read_some(0.5))
            check("a gap older than the ring -> resync (not the whole history)",
                  got and got[0]["event"] == "resync" and len(got) == 1)
            e.close()
        finally:
            web_server.RING_EVENTS = old
        eng.chat["messages"] = [{"role": "user", "kind": "text", "text": f"q{i} " + "x" * 1000} for i in range(500)]
        srv.broadcast({"type": "chat", "chat": eng.chat})
        stub = json.loads(srv._ring[-1][1].split("data: ", 1)[1])
        check("switching to a 500 KB chat puts a small stub in the stream (the chat itself by URL)",
              stub["type"] == "_big" and stub["of"] == "chat" and len(srv._ring[-1][1]) < 300)
    finally:
        srv.stop()


def t_retry():
    eng, srv = start()
    try:
        calls = srv.api.calls
        for _ in range(3):
            post(srv.port, "/rpc", {"method": "send_text", "args": ["hi"], "rid": "page1-7"}, COOKIE)
        check("a retried call (same request id) runs once", calls.count(("send", "hi", 0)) == 1, calls)
        check("... and the retry is logged", bool(logs("rpc send_text retried by the phone")))
        post(srv.port, "/rpc", {"method": "send_text", "args": ["again"], "rid": "page1-8"}, COOKIE)
        post(srv.port, "/rpc", {"method": "send_text", "args": ["again"]}, COOKIE)
        check("a new request id (or none) runs again", calls.count(("send", "again", 0)) == 2)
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
        check("the page is gzipped", r.getheader("Content-Encoding") == "gzip" and b"phone_bridge.js" in gzip.decompress(raw),
              f"{len(raw)} bytes on the wire")
        total = len(raw)
        for name in web_server.UI_FILES:
            if name.endswith(".js"):
                c.request("GET", "/" + name, headers={"Cookie": COOKIE, "Accept-Encoding": "gzip"})
                r = c.getresponse()
                total += len(r.read())
                if r.getheader("Content-Encoding") != "gzip":
                    check(f"{name} gzipped", False)
        check("page + scripts on the wire, gzipped", total < 120_000, f"{total} bytes")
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
    """The Mac window's UI as the phone gets it (web_server.phone_page) and its phone-first CSS (4.8)."""
    html = web_server.phone_page()
    for what, pat in [("viewport-fit=cover", "viewport-fit=cover"), ("safe-area insets", "safe-area-inset-bottom"),
                      ("phone class from the first paint", '<html lang="en" class="phone">'),
                      ("16 px inputs (no iOS zoom on focus)", ".phone select, .phone input, .phone textarea { font-size: 16px; }"),
                      ("44 px tap targets", ".phone .icon-btn { width: 44px; height: 44px"),
                      ("sidebars as full-screen sheets", ".phone .rightbar { position: fixed; inset: 0"),
                      ("settings as a full-screen sheet", ".phone dialog#settings { width: 100vw"),
                      ("light/dark from the system", "prefers-color-scheme: dark"),
                      ("home-screen meta", "apple-mobile-web-app-capable"), ("theme-color", 'name="theme-color"'),
                      ("manifest", "manifest.webmanifest"), ("camera / photo library (image file input)", 'accept="image/'),
                      ("paste images", 'addEventListener("paste"'), ("speaker button", 'id="phone-audio"'),
                      ("resync hook", "window.__resync"), ("warns before the phone cuts its own link", "PHONE_CUT")]:
        check(f"phone page: {what}", pat in html)
    check("phone page: the bridge loads before the UI's scripts",
          html.index("phone_bridge.js") < html.index('src="follow.js"') < html.index("window.__engine = "))
    check("phone page: charset first", html.index('<meta charset="utf-8">') < html.index("phone_bridge.js"))
    ui = "".join((Path(web_server.UI_DIR) / n).read_text() for n in web_server.UI_FILES if n != "phone_bridge.js")
    left = re.findall(r"[^\n]*__PHONE[^\n]*", ui)
    check("no Mac-only switches left in the shared UI except the layout, links, feedback, phone warnings and "
          "the first-run wizard", len(left) <= 10 and not any("disabled" in x or "readonly" in x for x in left), left)


def t_bridge():
    js = (Path(web_server.UI_DIR) / "phone_bridge.js").read_text()
    for what, pat in [("stands in for pywebview", "window.pywebview = { api }"), ("calls go to /rpc", 'fetchT("/rpc"'),
                      ("request ids against double runs", 'rid: CID + "-" + (++rpcSeq)'),
                      ("retries with back-off", "600 * 2 ** (attempt - 1)"), ("time limits", "new AbortController()"),
                      ("one EventSource with the page id", 'new EventSource("/events?cid=" + CID'),
                      ("Last-Event-ID / ?last= on reopen", '"&last=" + encodeURIComponent(lastId)'),
                      ("resync -> reload the state", 'addEventListener("resync"'),
                      ("big events fetched in order", 'ev.type === "_big"'),
                      ("events wait while the state loads", "hold++"),
                      ("no doubled messages after get_state", "ev.index < snapChat.n"),
                      ("heartbeat", 'fetch("/alive"'), ("watchdog on visibility/bfcache/online", '"pageshow"'),
                      ("reconnecting pill after 2.5 s", "setTimeout(showPill, 2500)"),
                      ("spoken replies as clips in order", "chain = chain.then(() => buf)"),
                      ("speaker on/off", 'post("/audio", { on })'),
                      ("hands-free voice chat: /mic", 'post("/mic", { on: true })'),
                      ("200 ms int16 chunks", "SEND_EVERY = 3200"), ("bounded mic queue", "queued >= MAX_QUEUED"),
                      ("no mic audio while a reply plays (no echo turns), keep-alive instead", "upload(new ArrayBuffer(0))"),
                      ("409 ends voice chat on the phone", "r.status === 409"),
                      ("mic needs https: says what to do", "isSecureContext"),
                      ("iOS audio session for voice chat", '"play-and-record"'),
                      ("folder dialog -> type a path", "choose_folder: () => askPath()"),
                      ("links open on the phone", 'window.open(url, "_blank"'),
                      ("composer above the keyboard (visualViewport)", "visualViewport"),
                      ("test mute switch", "mute=1")]:
        check(f"bridge: {what}", pat in js)


def t_selfrestart():
    """11.1a: the phone changes its own phone settings: the answer goes out first, then the server restarts
    (a server can't stop itself from inside one of its own requests)."""
    eng = FakeEngine()
    api = FakeApi(eng)
    srv = PhoneServer(api, eng)

    def update(changes):        # like Api.update_settings -> Engine.update_settings -> phone.apply_settings
        eng.settings.update(changes)
        srv.apply_settings()
        return eng.settings
    api.update_settings = update
    srv._wanted_hosts = lambda: ["127.0.0.1"]

    def free_port():
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            return sk.getsockname()[1]
    eng.settings["phone_port"] = free_port()      # never the app's 8765
    assert srv.start()
    port = srv.port
    try:
        t0 = time.monotonic()
        st, data = post(port, "/rpc", {"method": "update_settings", "args": [{"phone_enabled": False}]}, COOKIE)
        took = time.monotonic() - t0
        check("turning the phone off from the phone: the answer arrives at once", st == 200 and took < 1.0, f"{took:.2f} s")
        check("... then the server stops", wait_for(lambda: not srv.running(), 5))
        eng.settings["phone_enabled"] = True
        srv.apply_settings()
        check("the Mac can turn it back on", wait_for(srv.running, 5))
        port = srv.port
        newport = free_port()
        st, _ = post(port, "/rpc", {"method": "update_settings", "args": [{"phone_port": newport}]}, COOKIE)
        check("changing the port from the phone: answered, then the server moves",
              st == 200 and wait_for(lambda: srv.running() and srv.port == newport, 6), srv.port)
    finally:
        srv.stop()


GROUPS = {"page": t_page, "bridge": t_bridge, "selfrestart": t_selfrestart, "auth": t_auth, "retry": t_retry, "gzip": t_gzip, "logging": t_logging,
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
