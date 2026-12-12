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
  GET  /events     Server-Sent Events: one `data: <engine event JSON>` per engine event
  POST /audio/in   raw float32 mono 16 kHz PCM from the phone mic -> engine.feed_remote_audio()
  GET  /audio/out  Server-Sent Events with the TTS audio: `event: pcm` (base64 int16 mono 24 kHz),
                   `event: stop` (clear the queue), `event: end` (utterance finished). While at least
                   one /audio/out stream is open, engine.sink_file names the local TTS sink below, so
                   the kokoro-tts server sends speech to the phone instead of the Mac speakers.

TTS sink (local only): a TCP listener on 127.0.0.1:<random port>. Frames are a 4-byte little-endian
unsigned length followed by that many bytes of float32 mono 24 kHz PCM. Length 0 = stop (drop what is
queued), length 0xFFFFFFFF = end of utterance. Client: tts/remote_sink.py (RemoteSink).
"""

import asyncio
import base64
import hmac
import json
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
BACKLOG_WARN = 200          # log when a phone's stream queue grows past this (slow or dead link)


def _log(msg: str):
    """One concise line in CVA.log (stderr), prefixed "phone:"."""
    print(f"phone: {msg}", file=sys.stderr, flush=True)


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
        self._events: list = []     # [(asyncio.Queue, loop)] one per /events stream
        self._audio: list = []      # [(asyncio.Queue, loop)] one per /audio/out stream
        self._lock = threading.Lock()
        self._sink_sock = None
        self.sink_port = None
        self._ts_all: list = []      # every Tailscale address on the Mac (2+ = two Tailscale clients)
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
        for q, loop in clients:
            self._put(q, loop, None)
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
    def _put(q, loop, item):
        def put():
            n = q.qsize()
            if n == BACKLOG_WARN:
                _log(f"a phone stream has {n} events queued (slow or dead link)")
            if item is None or n < 2000:   # a stalled client drops events, never blocks
                q.put_nowait(item)
            elif n == 2000:
                _log("a phone stream is 2000 events behind: dropping events for it")
        try:
            loop.call_soon_threadsafe(put)
        except RuntimeError:   # loop closed
            pass

    def broadcast(self, ev: dict):
        """Send one engine event to every connected phone (called from main.py's emit)."""
        if not self._events:
            return
        data = "data: " + json.dumps(ev) + "\n\n"
        with self._lock:
            clients = list(self._events)
        for q, loop in clients:
            self._put(q, loop, data)

    def _audio_out(self, kind: str, pcm: bytes = b""):
        with self._lock:
            clients = list(self._audio)
        if not clients:
            return
        if kind == "pcm":
            a = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype="<f4")
            i16 = (np.clip(a, -1.0, 1.0) * 32767).astype("<i2").tobytes()
            msg = "event: pcm\ndata: " + base64.b64encode(i16).decode() + "\n\n"
        else:
            msg = f"event: {kind}\ndata: {{}}\n\n"
        for q, loop in clients:
            self._put(q, loop, msg)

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
        from starlette.responses import (FileResponse, HTMLResponse, JSONResponse, Response,
                                         StreamingResponse)
        from starlette.routing import Route

        server = self
        sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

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
                return Response("self.addEventListener('install', () => self.skipWaiting());\n"
                                "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n"
                                "self.addEventListener('fetch', () => {});\n",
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
                if not isinstance(args, list):
                    raise ValueError
            except Exception:
                return JSONResponse({"error": "bad request"}, status_code=400)
            fn = getattr(server.api, method, None) if method in ALLOWED else None
            if fn is None:
                return JSONResponse({"error": f"{method} is not allowed from the phone"}, status_code=403)
            if method == "update_settings":
                changes = args[0] if args and isinstance(args[0], dict) else {}
                args = [{k: v for k, v in changes.items() if not k.startswith(PROTECTED_KEYS)}]
            t0 = time.monotonic()
            try:
                result = await run_in_threadpool(fn, *args)
            except Exception as e:
                _log(f"rpc {method} failed: {type(e).__name__}: {e}")
                return JSONResponse({"error": str(e)}, status_code=500)
            took = time.monotonic() - t0
            if took > SLOW_REQUEST_S:
                _log(f"rpc {method} took {took:.1f} s on the Mac")
            return JSONResponse({"result": result})

        def stream(kind: str):
            async def handler(request):
                q: asyncio.Queue = asyncio.Queue()
                entry = (q, asyncio.get_running_loop())
                with server._lock:
                    (server._audio if kind == "audio" else server._events).append(entry)
                    n_open = len(server._events) + len(server._audio)
                if kind == "audio":
                    server._update_sink_file()
                peer, t_open = _peer(request.scope), time.monotonic()
                _log(f"+ {kind} stream from {peer} ({n_open} open)")

                async def gen():
                    why = "client closed"
                    try:
                        yield ": connected\n\n"
                        while True:
                            try:
                                item = await asyncio.wait_for(q.get(), 15)
                            except asyncio.TimeoutError:
                                yield ": keepalive\n\n"
                                continue
                            if item is None:
                                why = "server closed it"
                                return
                            yield item
                    except BaseException as e:
                        why = "client went away" if isinstance(e, asyncio.CancelledError) else type(e).__name__
                        raise
                    finally:
                        with server._lock:
                            lst = server._audio if kind == "audio" else server._events
                            if entry in lst:
                                lst.remove(entry)
                        if kind == "audio":
                            server._update_sink_file()
                        _log(f"- {kind} stream from {peer} after {time.monotonic() - t_open:.0f} s ({why})")

                return StreamingResponse(gen(), media_type="text/event-stream", headers=sse_headers)
            return handler

        async def audio_in(request):
            body = await request.body()
            if len(body) > MAX_MIC_POST or len(body) % 4:
                return JSONResponse({"error": "bad audio"}, status_code=400)
            if body:
                a = np.frombuffer(body, dtype="<f4").astype(np.float32)
                await run_in_threadpool(server.engine.feed_remote_audio, a)
            return JSONResponse({"ok": True})

        routes = [
            Route("/", index),
            Route("/manifest.webmanifest", manifest),
            Route("/rpc", rpc, methods=["POST"]),
            Route("/events", stream("events")),
            Route("/audio/out", stream("audio")),
            Route("/audio/in", audio_in, methods=["POST"]),
            Route("/{name:path}", static),
        ]
        inner = Starlette(routes=routes)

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
            if path in ("/events", "/audio/out"):
                return await inner(scope, receive, send) if not from_query else await _with_cookie(scope, receive, send)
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
