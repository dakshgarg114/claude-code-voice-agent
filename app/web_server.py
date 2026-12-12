"""Item 15: serve the app to a phone browser (PWA). The phone streams its mic to the Mac (the Mac runs
speech-to-text and Claude) and the Mac streams the spoken replies back to the phone.

Security (6.5): settings["phone_network"] picks where it listens: "local" = 127.0.0.1 only (for
`tailscale serve`), "tailscale" (the default) = 127.0.0.1 plus the Mac's Tailscale address (100.x, so
only devices on your tailnet can reach it), "lan" = every interface (0.0.0.0: anyone on the Wi-Fi who
has the link; clearly warned in Settings). EVERY request needs the token (settings["phone_token"]): `?token=` on the first load, then an HttpOnly SameSite=Strict
cookie. The token is required on localhost too. Anyone with it controls this Mac's agent.

Transport is plain HTTP (no WebSocket library is installed in .venv, and uvicorn needs one for
WebSockets), which also passes cleanly through `tailscale serve`:
  POST /rpc        {"method", "args"} -> {"result"} | {"error"}   (allowlisted Api methods only)
  GET  /events     Server-Sent Events: one `id: <boot>-<seq>` + `data: <engine event JSON>` per engine
                   event; `event: ping` every 10 s when idle; `event: resync` when a reconnecting page
                   (Last-Event-ID or ?last=) missed more than the replay ring holds. ?cid=<page id>.
  POST /alive      the page's heartbeat (X-CVA-Client: <page id>, every 10 s); streams of a page that
                   went quiet for 30 s are closed (a phone that vanished without closing them)
  POST /audio/in   raw mono 16 kHz PCM from the phone mic (?fmt=i16: int16, else float32)
                   -> engine.feed_remote_audio()
  GET  /audio/out  Server-Sent Events with the TTS audio: `event: ulaw` (base64 8-bit mu-law mono
                   24 kHz, paced to <= 2 s ahead of playback), `event: stop` (clear the queue),
                   `event: end` (utterance finished). While at least one /audio/out stream is open,
                   engine.sink_file names the local TTS sink below, so the kokoro-tts server sends
                   speech to the phone instead of the Mac speakers.

TTS sink (local only): a TCP listener on 127.0.0.1:<random port>. Frames are a 4-byte little-endian
unsigned length followed by that many bytes of float32 mono 24 kHz PCM. Length 0 = stop (drop what is
queued), length 0xFFFFFFFF = end of utterance. Client: tts/remote_sink.py (RemoteSink).
"""

import asyncio
import base64
import collections
import hmac
import json
import logging
import os
import secrets
import socket
import struct
import sys
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs

import numpy as np

from paths import ICON_PNG as ICON, UI_DIR

COOKIE = "va_phone"
STOP_LEN, END_LEN = 0, 0xFFFFFFFF
MAX_FRAME = 8 * 1024 * 1024
MAX_MIC_POST = 1024 * 1024
TTS_SR = 24000
SLOW_REQUEST_S = 1.0        # log requests slower than this
KEEPALIVE_S = 10.0          # an idle stream gets an `event: ping` this often (the page's watchdog sees it)
HEARTBEAT_DEAD_S = 30.0     # a page that sent no heartbeat (POST /alive, every 10 s) for this long is gone
WRITE_STALL_S = 30.0
RING_EVENTS, RING_BYTES = 2000, 4 * 1024 * 1024   # recent events kept for phones that reconnect
AUDIO_LEAD_S = 2.0          # speech is sent at most this far ahead of the phone's playback
MU = 255.0


def ulaw_encode(a: np.ndarray) -> bytes:
    """float32 [-1, 1] -> 8-bit mu-law (continuous companding, mu = 255): half the bytes of int16
    for speech that sounds the same on a phone. phone_bridge.js decodes it with a 256-entry table."""
    x = np.clip(np.asarray(a, dtype=np.float32), -1.0, 1.0)
    y = np.sign(x) * np.log1p(MU * np.abs(x)) / np.log1p(MU)
    return np.round((y + 1.0) * 127.5).astype(np.uint8).tobytes()


def ulaw_decode(b: bytes) -> np.ndarray:
    y = np.frombuffer(b, dtype=np.uint8).astype(np.float32) / 127.5 - 1.0
    return (np.sign(y) * (np.power(1.0 + MU, np.abs(y)) - 1.0) / MU).astype(np.float32)


RESYNC = "event: resync\ndata: {}\n\n"            # "you missed too much: reload the state"        # ... and so is a stream whose writes are stuck this long without heartbeats
BACKLOG_WARN = 200          # log when a phone's stream queue grows past this (slow or dead link)


def _log(msg: str):
    """One concise line in CVA.log (stderr), prefixed "phone:"."""
    print(f"phone: {msg}", file=sys.stderr, flush=True)


class _Stream:
    """One open /events or /audio/out response. `cid` is the page's id (?cid=), None for old pages."""

    def __init__(self, kind, cid, peer, loop):
        self.kind, self.cid, self.peer, self.loop = kind, cid, peer, loop
        self.q: asyncio.Queue = asyncio.Queue()
        self.t_open = time.monotonic()
        self.why = None           # why the server ended it


class _QuietStalled(logging.Filter):
    """uvicorn logs an error when an app returns mid-response; the SSE handler does that on purpose to
    drop a dead phone's connection (and logs its own line)."""

    def filter(self, record):
        return "returned without completing response" not in str(record.msg)


logging.getLogger("uvicorn.error").addFilter(_QuietStalled())


def _peer(scope) -> str:
    c = scope.get("client")
    return c[0] if c else "?"

# Api methods the phone may call. Never Mac dialogs (choose_folder).
ALLOWED = {
    "get_state", "send_text", "set_listening", "stop", "new_chat", "open_chat", "delete_chat",
    "stop_chat", "chats_overview", "set_chat_model", "cli_info", "tools_overview", "context_info", "about_info", "chat_image", "audio_devices",
    "update_settings", "answer_prompt", "replay", "get_recording", "get_custom_words", "add_custom_word", "remove_custom_word", "stop_agent", "archive_agent", "archive_finished_agents", "delete_agent",
    "set_mode", "get_agents", "get_agent", "message_agent", "set_direct_agent", "phone_info", "set_ui_playing",
    "rename_chat", "ws_list", "ws_read", "lib_list", "lib_read",
    "sched_list", "sched_pause", "sched_update", "sched_delete",   # 4.7 Schedules tab
}
# Deliberately NOT allowed: choose_folder, open_url (act on the Mac's screen),
# set_remote_control (exposure stays a Mac-side decision), ws_write/ws_new and every lib_* method
# except lib_list/lib_read (writing CLAUDE.md, agents, skills and .claude/ files in the workspace could
# change what the agent is allowed to run; lib_start_agent spawns helpers).
# settings the phone may not change (exposure, auth, and the permission switch stay on the Mac)
PROTECTED_KEYS = ("phone_", "full_access", "setup_", "auto_approve_helpers",   # R6 wizard; 4.1 auto-approve
                  "disabled_tools", "disabled_mcp", "allow", "max_agent",            # 5.9: tool permissions
                  "screen_control", "migrations")                                    # 6.8 / 6.5


NETWORKS = ("local", "tailscale", "lan")


def network_mode(settings: dict) -> str:
    """6.5: where the phone server listens. Settings without phone_network are the old meaning of
    phone_lan (True = 0.0.0.0, False = 127.0.0.1); the engine's default is "tailscale"."""
    m = settings.get("phone_network")
    if m in NETWORKS:
        return m
    return "lan" if settings.get("phone_lan") else "local"


def bind_hosts(mode: str, ts_ip: str | None) -> list:
    """The addresses to listen on. Tailscale mode always includes 127.0.0.1 (tailscale serve proxies
    there) and adds the Tailscale address when Tailscale is up."""
    if mode == "lan":
        return ["0.0.0.0"]
    if mode == "tailscale" and ts_ip:
        return ["127.0.0.1", ts_ip]
    return ["127.0.0.1"]


def _lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))   # UDP connect sends nothing; picks the LAN interface
            return s.getsockname()[0]
    except OSError:
        return None


def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class PhoneServer:
    KEEPALIVE = KEEPALIVE_S

    def __init__(self, api, engine):
        self.api = api
        self.engine = engine
        self.server = None          # uvicorn.Server
        self.thread = None
        self.host = None
        self.hosts = []
        self.port = None
        self.ts_ip = None
        import tailscale
        self.tailscale_ip = tailscale.ip4      # 6.5: injectable (tests use a fake)
        self._events: list = []     # [_Stream] one per /events stream
        self._audio: list = []      # [_Stream] one per /audio/out stream
        self._alive: dict = {}      # page id (cid) -> time.monotonic() of its last request or heartbeat
        # every event gets an SSE id "<boot>-<seq>"; a page that reconnects says which one it saw last
        # (Last-Event-ID, or ?last=) and gets what it missed from this ring, or RESYNC if it's gone
        self._boot = secrets.token_hex(3)
        self._seq = 0
        self._ring: collections.deque = collections.deque()    # (seq, data)
        self._ring_bytes = 0
        self._lock = threading.Lock()
        self._sink_sock = None
        self.sink_port = None
        self._ts_all: list = []      # every Tailscale address on the Mac (2+ = two Tailscale clients)
        self._rids: collections.OrderedDict = collections.OrderedDict()   # request id -> Future (retries)
        self._auth_logged: dict = {}  # ip -> last time a refused request was logged (one line a minute)

    # ------------------------------------------------------------ lifecycle

    @property
    def settings(self) -> dict:
        return self.engine.settings

    def token(self) -> str:
        tok = self.settings.get("phone_token")
        if not tok:
            tok = secrets.token_urlsafe(24)
            try:   # save directly: engine.update_settings would also rebuild the Claude client
                from engine import SETTINGS_FILE
                self.engine.settings["phone_token"] = tok
                self.engine._write_json(SETTINGS_FILE, self.engine.settings)
            except Exception:
                self.engine.update_settings({"phone_token": tok})
        return tok

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def _wanted_hosts(self) -> list:
        mode = network_mode(self.settings)
        ts = None
        if mode == "tailscale":
            try:
                ts = self.tailscale_ip()
            except Exception:
                ts = None
        self.ts_ip = ts
        if mode == "tailscale":
            import tailscale
            self._ts_all = tailscale.all_ips()
            if len(self._ts_all) > 1:
                _log(f"two Tailscale clients are running ({', '.join(self._ts_all)}); using {ts}, the one "
                     "the Mac routes tailnet traffic through")
        return bind_hosts(mode, ts)

    def apply_settings(self):
        """Start, stop or restart to match the phone_* settings (call after they change)."""
        want = bool(self.settings.get("phone_enabled"))
        hosts = self._wanted_hosts() if want else []
        ps = self.settings.get("phone_port")
        port_changed = ps is not None and int(ps) != 0 and int(ps) != self.port     # 0 = any free port (tests)
        if self.running() and (not want or hosts != self.hosts or port_changed):
            self.stop()
        if want and not self.running():
            self.start()

    def start(self, port: int | None = None) -> bool:
        import uvicorn

        if self.running():
            return True
        self.token()
        self.hosts = self._wanted_hosts()
        self.host = self.hosts[-1]
        self.port = int(port if port is not None else (self.settings.get("phone_port") or 8765))
        socks = []
        try:
            for h in self.hosts:
                sk = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sk.bind((h, self.port))
                if self.port == 0:      # tests: every address on the same (random) port
                    self.port = sk.getsockname()[1]
                sk.listen(64)
                sk.setblocking(False)
                socks.append(sk)
        except OSError as e:
            for sk in socks:
                sk.close()
            print(f"phone server: could not listen on {', '.join(self.hosts)}:{self.port} ({e})", file=sys.stderr)
            return False
        self._start_sink()
        config = uvicorn.Config(self.app(), host=self.hosts[0], port=self.port, log_level="warning",
                                lifespan="off", ws="none", timeout_graceful_shutdown=1,
                                # Safari reuses idle connections for longer than uvicorn's 5 s default; a POST
                                # sent just as the server closes one fails ("network connection was lost")
                                timeout_keep_alive=75,
                                access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": socks}, daemon=True,
                                       name="phone-server")
        self.thread.start()
        t0 = time.monotonic()
        while not self.server.started and self.thread.is_alive() and time.monotonic() - t0 < 5:
            time.sleep(0.02)
        if not self.server.started:
            print(f"phone server: could not start on {self.host}:{self.port}", file=sys.stderr)
            self.stop()
            return False
        print("phone server on " + ", ".join(f"http://{h}:{self.port}" for h in self.hosts), file=sys.stderr)
        return True

    def stop(self):
        with self._lock:
            clients = self._events + self._audio
            self._events, self._audio = [], []
        for st in clients:
            st.why = "server stopping"
            self._put(st, None)
        self._update_sink_file()
        if self.server:
            self.server.should_exit = True
        if self.thread:
            self.thread.join(5)
        self.server = self.thread = None
        if self._sink_sock:
            try:
                self._sink_sock.close()
            except OSError:
                pass
            self._sink_sock = None

    def info(self) -> dict:
        tok = self.settings.get("phone_token") or ""
        port = self.port or int(self.settings.get("phone_port") or 8765)
        mode = network_mode(self.settings)
        lan = mode == "lan"
        ip = _lan_ip() if lan else None
        if self.running() and mode == "tailscale" and not self.ts_ip:
            self.apply_settings()           # Tailscale came up since the server started: listen there too
        import tailscale
        if self.running() and mode == "tailscale" and self.ts_ip and self.tailscale_ip is tailscale.ip4:
            routed = tailscale.routed_ip()
            if routed and routed != self.ts_ip:       # the tailnet now goes through another address
                _log(f"Tailscale address changed from {self.ts_ip} to {routed}: listening there instead")
                self.apply_settings()
        https = self.settings.get("phone_https_url") or None
        ts_url = f"http://{self.ts_ip}:{port}/?token={tok}" if (mode == "tailscale" and self.ts_ip) else None
        note = None
        if mode == "tailscale" and not self.ts_ip:
            note = "Tailscale isn't connected on this Mac, so only this Mac can reach the server right now."
        elif mode == "tailscale" and len(self._ts_all) > 1:
            note = (f"Two Tailscale clients are running on this Mac ({', '.join(self._ts_all)}). Your phone can "
                    f"only reach {self.ts_ip}; the other address drops connections. Quit one of them (for "
                    "Homebrew's: sudo brew services stop tailscale) and keep the Tailscale app.")
        elif mode == "lan":
            note = "LAN: anyone on your Wi-Fi network who has the link can control Claude on this Mac."
        return {
            "enabled": bool(self.settings.get("phone_enabled")), "lan": lan, "network": mode,
            "running": self.running(), "token": tok, "url": f"http://127.0.0.1:{port}/?token={tok}",
            "lan_url": f"http://{ip}:{port}/?token={tok}" if ip else None,
            "tailscale_ip": self.ts_ip, "tailscale_url": ts_url,
            "https_url": f"{https.rstrip('/')}/?token={tok}" if https else None, "note": note,
            "pair_url": (f"{https.rstrip('/')}/?token={tok}" if https else ts_url or
                         (f"http://{ip}:{port}/?token={tok}" if ip else None)),
        }

    # ------------------------------------------------------------ fan-out (any thread)

    @staticmethod
    def _put(st, item, flush=False):
        q = st.q

        def put():
            if flush:          # "stop": drop the speech still queued for this phone
                keep = [x for x in (q.get_nowait() for _ in range(q.qsize())) if not isinstance(x, tuple)]
                for x in keep:
                    q.put_nowait(x)
                if None in keep:
                    return
            n = q.qsize()
            if n == BACKLOG_WARN:
                _log(f"{st.kind} stream from {st.peer} has {n} items queued (slow or dead link)")
            if item is None or n < 2000:   # a stalled client drops events, never blocks
                q.put_nowait(item)
            elif n == 2000:
                _log(f"{st.kind} stream from {st.peer} is 2000 items behind: dropping for it")
        try:
            st.loop.call_soon_threadsafe(put)
        except RuntimeError:   # loop closed
            pass

    def broadcast(self, ev: dict):
        """Send one engine event to every connected phone (called from main.py's emit). Kept in the
        ring even with no phone connected, so a phone that drops mid-reply gets the rest on reconnect.
        Mic levels (12 a second, useless later) get no id and aren't kept."""
        if not self.running():
            return
        body = json.dumps(ev)
        with self._lock:      # ids, ring order and queue order must agree
            if ev.get("type") == "level":
                if not self._events:
                    return
                data = "data: " + body + "\n\n"
            else:
                self._seq += 1
                data = f"id: {self._boot}-{self._seq}\ndata: {body}\n\n"
                self._ring.append((self._seq, data))
                self._ring_bytes += len(data)
                while len(self._ring) > RING_EVENTS or self._ring_bytes > RING_BYTES:
                    self._ring_bytes -= len(self._ring.popleft()[1])
            for st in self._events:
                self._put(st, data)

    def _missed(self, last: str):
        """Events after id `last` (call with the lock held): a list, or None when the ring can't
        cover the gap (another server run, or too old)."""
        boot, _, n = (last or "").partition("-")
        if boot != self._boot or not n.isdigit():
            return None
        n = int(n)
        if n >= self._seq:
            return []
        if not self._ring or self._ring[0][0] > n + 1:
            return None
        return [d for s, d in self._ring if s > n]

    def _audio_out(self, kind: str, pcm: bytes = b""):
        with self._lock:
            clients = list(self._audio)
        if not clients:
            return
        if kind == "pcm":    # (data, seconds): the stream paces it (see sse())
            a = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype="<f4")
            msg = ("event: ulaw\ndata: " + base64.b64encode(ulaw_encode(a)).decode() + "\n\n", len(a) / TTS_SR)
        else:
            msg = f"event: {kind}\ndata: {{}}\n\n"
        for st in clients:
            self._put(st, msg, flush=kind == "stop")

    # ------------------------------------------------------------ TTS sink (local TCP)

    def _start_sink(self):
        if self._sink_sock:
            return
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(4)
        self._sink_sock = s
        self.sink_port = s.getsockname()[1]
        threading.Thread(target=self._sink_accept, args=(s,), daemon=True, name="phone-sink").start()

    def _sink_accept(self, s):
        while True:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=self._sink_conn, args=(conn,), daemon=True).start()

    def _sink_conn(self, conn):
        with conn:
            while True:
                try:
                    head = _recv_exact(conn, 4)
                    if head is None:
                        return
                    (n,) = struct.unpack("<I", head)
                    if n == STOP_LEN:
                        self._audio_out("stop")
                        continue
                    if n == END_LEN:
                        self._audio_out("end")
                        continue
                    if n > MAX_FRAME:
                        return
                    body = _recv_exact(conn, n)
                    if body is None:
                        return
                    self._audio_out("pcm", body)
                except OSError:
                    return

    def _update_sink_file(self):
        """Phone listening -> phone sink; else the echo-cancelling engine's sink (4.9); else none."""
        import aec

        path = getattr(self.engine, "sink_file", None)
        if not path:
            return
        phone = self.sink_port if (self._audio and self.sink_port) else None
        aec.write_sink_file(path, aec.sink_target(phone, getattr(self.engine, "aec_sink_port", None)))

    # ------------------------------------------------------------ the web app

    def _authed(self, scope) -> tuple[bool, bool]:
        """(allowed, token came in the query string)"""
        want = (self.settings.get("phone_token") or "").encode()
        if not want:
            return False, False
        q = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token", [""])[0]
        if q and hmac.compare_digest(q.encode(), want):
            return True, True
        cookies = SimpleCookie()
        for k, v in scope.get("headers", []):
            if k == b"cookie":
                try:
                    cookies.load(v.decode("latin-1"))
                except Exception:
                    pass
        c = cookies.get(COOKIE)
        return bool(c and hmac.compare_digest(c.value.encode(), want)), False

    def app(self):
        from starlette.applications import Starlette
        from starlette.concurrency import run_in_threadpool
        from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
        from starlette.routing import Route

        server = self

        async def index(_request):
            html = (UI_DIR / "index.html").read_text()
            head = ('<meta name="apple-mobile-web-app-capable" content="yes">\n'
                    '<meta name="mobile-web-app-capable" content="yes">\n'
                    '<meta name="apple-mobile-web-app-title" content="CVA">\n'
                    '<meta name="apple-mobile-web-app-status-bar-style" content="default">\n'
                    '<link rel="manifest" href="/manifest.webmanifest">\n'
                    '<link rel="apple-touch-icon" href="/icon.png">\n'
                    '<script src="/bridge.js"></script>\n')
            i = html.find("<script")
            html = html[:i] + head + html[i:] if i >= 0 else head + html
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})

        async def manifest(_request):
            # iOS home-screen apps get their own cookie jar, so the start URL carries the token
            # (this file is only served to requests that already have it).
            tok = server.settings.get("phone_token") or ""
            return JSONResponse({
                "name": "CVA – Claude Code Voice Agent", "short_name": "CVA", "display": "standalone",
                "start_url": f"/?token={tok}", "scope": "/", "background_color": "#F7F6F2",
                "theme_color": "#F7F6F2", "orientation": "portrait", "id": "/",
                "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                          {"src": "/icon.png", "sizes": "192x192", "type": "image/png"}],
            }, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})

        async def static(request):
            name = request.path_params["name"]
            if name == "bridge.js":
                path = UI_DIR / "phone_bridge.js"
            elif name == "sw.js":
                # no fetch handler: an empty one makes every request (rpc, streams, mic) wait for the
                # worker to start first, which on iOS can take a while after the phone was idle
                return Response("self.addEventListener('install', () => self.skipWaiting());\n"
                                "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n",
                                media_type="text/javascript", headers={"Cache-Control": "no-store"})
            elif name == "icon.png":
                path = ICON
            else:
                path = (UI_DIR / name).resolve()
                if UI_DIR.resolve() not in path.parents or not path.is_file():
                    return Response("not found", status_code=404)
            return FileResponse(path, headers={"Cache-Control": "no-store"})

        async def rpc(request):
            try:
                body = await request.json()
                method, args = body.get("method"), body.get("args") or []
                rid = str(body.get("rid") or "")[:80]
                if not isinstance(args, list):
                    raise ValueError
            except Exception:
                return JSONResponse({"error": "bad request"}, status_code=400)
            if rid and rid in server._rids:
                # the page retried a call whose answer it never got (the link dropped): answer it
                # from the first try instead of running it again (no double-sent messages)
                _log(f"rpc {method} retried by the phone: answering from the first try")
                status, payload = await asyncio.shield(server._rids[rid])
                return JSONResponse(payload, status_code=status)
            fut = asyncio.get_running_loop().create_future()
            if rid:
                server._rids[rid] = fut
                while len(server._rids) > 300:
                    server._rids.popitem(last=False)
            try:
                status, payload = await call_rpc(method, args)
            except BaseException:
                server._rids.pop(rid, None)
                fut.cancel()
                raise
            fut.set_result((status, payload))
            return JSONResponse(payload, status_code=status)

        async def call_rpc(method, args):
            fn = getattr(server.api, method, None) if method in ALLOWED else None
            if fn is None:
                return 403, {"error": f"{method} is not allowed from the phone"}
            if method == "update_settings":
                changes = args[0] if args and isinstance(args[0], dict) else {}
                args = [{k: v for k, v in changes.items() if not k.startswith(PROTECTED_KEYS)}]
            t0 = time.monotonic()
            try:
                result = await run_in_threadpool(fn, *args)
            except Exception as e:
                _log(f"rpc {method} failed: {type(e).__name__}: {e}")
                return 500, {"error": str(e)}
            took = time.monotonic() - t0
            if took > SLOW_REQUEST_S:
                _log(f"rpc {method} took {took:.1f} s on the Mac")
            return 200, {"result": result}

        async def alive(_request):
            return Response(status_code=204)   # the guard already noted the page's id (X-CVA-Client)

        async def sse(scope, receive, send, kind):
            """/events and /audio/out. Written as a bare ASGI app (not StreamingResponse) so it can tell
            a phone that vanished (no FIN: screen locked, Wi-Fi -> cellular, Tailscale path change) from
            a slow one: such a stream is closed after HEARTBEAT_DEAD_S without heartbeats, and a newer
            stream from the same page (same cid) replaces the old one at once."""
            qs = parse_qs(scope.get("query_string", b"").decode("latin-1"))
            cid = (qs.get("cid") or [""])[0][:64] or None
            loop = asyncio.get_running_loop()
            st = _Stream(kind, cid, _peer(scope), loop)
            last = (qs.get("last") or [""])[0]
            for k, v in scope.get("headers", []):
                if k == b"last-event-id" and v:        # the browser's own reconnect
                    last = v.decode("latin-1")
            replay = []
            with server._lock:
                lst = server._audio if kind == "audio" else server._events
                old = [o for o in lst if cid and o.cid == cid]
                for o in old:
                    lst.remove(o)
                    o.why = "replaced by a newer stream from the same page"
                if kind == "events" and last:
                    replay = server._missed(last)
                    for d in (replay if replay is not None else [RESYNC]):
                        st.q.put_nowait(d)
                lst.append(st)
                n_open = len(server._events) + len(server._audio)
            for o in old:
                server._put(o, None)
            if cid:
                server._alive[cid] = time.monotonic()
                if len(server._alive) > 200:        # forget pages not seen for an hour
                    for k in [k for k, t in server._alive.items() if time.monotonic() - t > 3600]:
                        server._alive.pop(k, None)
            if kind == "audio":
                server._update_sink_file()
            note = ""
            if last and kind == "events":
                note = ", resync" if replay is None else f", replayed {len(replay)}"
            _log(f"+ {kind} stream from {st.peer}{' (replaces a stale one)' if old else ''}{note} ({n_open} open)")

            async def listen():
                while (await receive())["type"] != "http.disconnect":
                    pass
                st.why = st.why or "client went away"
                st.q.put_nowait(None)
            listener = loop.create_task(listen())

            def stale():
                return not cid or time.monotonic() - server._alive.get(cid, 0) > HEARTBEAT_DEAD_S

            async def write(body: bytes):
                msg = {"type": "http.response.body", "body": body, "more_body": True}
                t0 = time.monotonic()
                while True:
                    try:
                        return await asyncio.wait_for(send(msg), 5)
                    except asyncio.TimeoutError:      # the phone isn't reading: slow, or gone?
                        if st.why or (stale() and time.monotonic() - t0 > WRITE_STALL_S):
                            st.why = st.why or f"writes stuck for {time.monotonic() - t0:.0f} s, no heartbeat"
                            raise

            stalled = False
            try:
                await send({"type": "http.response.start", "status": 200, "headers": [
                    (b"content-type", b"text/event-stream"), (b"cache-control", b"no-cache"),
                    (b"x-accel-buffering", b"no")]})
                await write(b"retry: 2000\n: connected\n\n")
                last_check = time.monotonic()
                play_until = 0.0        # audio: when the phone will have played what it was sent
                while True:
                    try:
                        item = await asyncio.wait_for(st.q.get(), server.KEEPALIVE)
                    except asyncio.TimeoutError:
                        item = b"event: ping\ndata: {}\n\n"
                    if item is None:
                        st.why = st.why or "server closed it"
                        break
                    if isinstance(item, tuple):
                        # Speech is made faster than real time. Sent in a burst, it fills the phone's link
                        # (and every buffer on the way), and events and requests queue behind it: the
                        # "lag after the first message". Keep at most AUDIO_LEAD_S ahead of playback.
                        item, dur = item
                        ahead = play_until - time.monotonic()
                        if ahead > AUDIO_LEAD_S:
                            await asyncio.sleep(ahead - AUDIO_LEAD_S)
                        play_until = max(play_until, time.monotonic() + 0.15) + dur
                    elif isinstance(item, str) and item.startswith("event: stop"):
                        play_until = 0.0
                    now = time.monotonic()
                    if now - last_check >= server.KEEPALIVE:
                        last_check = now
                        if cid and stale():
                            st.why = f"no heartbeat for {HEARTBEAT_DEAD_S:.0f} s (phone gone)"
                            break
                    await write(item if isinstance(item, bytes) else item.encode())
            except asyncio.TimeoutError:
                stalled = True
            except OSError:
                st.why = st.why or "connection error"
            finally:
                listener.cancel()
                with server._lock:
                    lst = server._audio if kind == "audio" else server._events
                    if st in lst:
                        lst.remove(st)
                if kind == "audio":
                    server._update_sink_file()
                _log(f"- {kind} stream from {st.peer} after {time.monotonic() - st.t_open:.0f} s ({st.why})")
            if not stalled and st.why != "client went away":
                try:   # end the response properly; a stuck one is dropped (uvicorn closes the socket)
                    await asyncio.wait_for(send({"type": "http.response.body", "body": b"", "more_body": False}), 2)
                except (asyncio.TimeoutError, OSError):
                    pass

        async def audio_in(request):
            body = await request.body()
            i16 = request.query_params.get("fmt") == "i16"     # the page sends int16 (half the bytes)
            if len(body) > MAX_MIC_POST or len(body) % (2 if i16 else 4):
                return JSONResponse({"error": "bad audio"}, status_code=400)
            if body:
                a = (np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0 if i16
                     else np.frombuffer(body, dtype="<f4").astype(np.float32))
                await run_in_threadpool(server.engine.feed_remote_audio, a)
            return JSONResponse({"ok": True})

        routes = [
            Route("/", index),
            Route("/manifest.webmanifest", manifest),
            Route("/rpc", rpc, methods=["POST"]),
            Route("/alive", alive, methods=["POST"]),
            Route("/audio/in", audio_in, methods=["POST"]),
            Route("/{name:path}", static),
        ]
        from starlette.middleware.gzip import GZipMiddleware
        # get_state carries the whole open chat (750 KB for a long one) and the page + scripts are
        # ~250 KB: gzip makes them 5-10x smaller on a phone link. The SSE streams don't go through it.
        inner = GZipMiddleware(Starlette(routes=routes), minimum_size=1024, compresslevel=5)

        async def guarded(scope, receive, send):
            if scope["type"] != "http":
                return await inner(scope, receive, send)
            ok, from_query = server._authed(scope)
            if ok and scope.get("method") not in ("GET", "HEAD"):
                # CSRF: state-changing requests must come from this origin
                headers = dict(scope.get("headers", []))
                origin = headers.get(b"origin", b"").decode("latin-1")
                host = headers.get(b"host", b"").decode("latin-1")
                if origin and origin.split("://", 1)[-1] != host:
                    ok = False
            if not ok:
                peer, now = _peer(scope), time.monotonic()
                if now - server._auth_logged.get(peer, -1e9) > 60:
                    server._auth_logged[peer] = now
                    _log(f"refused {scope.get('method')} {scope.get('path')} from {peer} (missing or wrong token)")
                await Response("Forbidden: open the link with ?token=… from the Mac app's settings.",
                               status_code=403)(scope, receive, send)
                return
            path = scope.get("path", "")
            for k, v in scope.get("headers", []):
                if k == b"x-cva-client":           # the page's id: any request counts as a heartbeat
                    server._alive[v.decode("latin-1")[:64]] = time.monotonic()
            if path in ("/events", "/audio/out"):
                return await sse(scope, receive, send, "audio" if path == "/audio/out" else "events")
            t0 = time.monotonic()
            try:
                if from_query:
                    return await _with_cookie(scope, receive, send)
                return await inner(scope, receive, send)
            except Exception as e:
                _log(f"{scope.get('method')} {path} from {_peer(scope)} failed: {type(e).__name__}: {e}")
                raise
            finally:
                took = time.monotonic() - t0
                if took > SLOW_REQUEST_S:
                    _log(f"slow request: {scope.get('method')} {path} from {_peer(scope)} took {took:.1f} s")

        async def _with_cookie(scope, receive, send):
            tok = server.settings.get("phone_token")
            cookie = (f"{COOKIE}={tok}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict").encode()

            async def send_with_cookie(msg):
                if msg["type"] == "http.response.start":
                    msg = {**msg, "headers": list(msg.get("headers", [])) + [(b"set-cookie", cookie)]}
                await send(msg)
            await inner(scope, receive, send_with_cookie)

        return guarded
