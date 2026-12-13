"""Phone access: the SAME UI as the Mac window (app/ui/index.html + its scripts), served to a phone
browser with app/ui/phone_bridge.js standing in for pywebview (11.1a, 2026-12: "the phone does everything
the Mac window can"; one UI to maintain).

Security (6.5): settings["phone_network"] picks where it listens: "local" = 127.0.0.1 only (for
`tailscale serve`), "tailscale" (the default) = 127.0.0.1 plus the Mac's Tailscale address (100.x, so
only devices on your tailnet can reach it), "lan" = every interface (0.0.0.0: anyone on the Wi-Fi who
has the link; clearly warned in Settings). EVERY request needs the token (settings["phone_token"]):
`?token=` on the first load, then an HttpOnly SameSite=Strict cookie. The token is required on
localhost too. Anyone with it can do everything the Mac window can (the user's decision, 2026-12-13:
every setting, including full access, screen control and the phone settings themselves).

Transport (kept from the 2026-12 connectivity work; see docs/dev-history/PROGRESS.md):
  Mac -> phone   GET /events  ONE Server-Sent Events stream of the engine's own events (what the Mac
                 window gets), each with an id "<boot>-<seq>". A reconnect (Last-Event-ID or ?last=)
                 gets exactly what it missed from a bounded ring, or `event: resync` when the ring can't
                 cover the gap (the page reloads its state with get_state). Events bigger than BIG_EVENT
                 (a whole chat, the agent tree, ...) travel as {"type": "_big", "url": "/big/<id>"}: the
                 page fetches them gzipped, in order. Mic levels are not sent (the phone shows its own).
                 `event: ping` every 15 s (the page's watchdog needs to see it).
  phone -> Mac   POST /rpc {method, args, rid}: one Api method (app/main.py), its result as gzipped JSON.
                 A request id makes a retried call run once (the retry gets the first answer). Every Api
                 method is allowed except native Mac dialogs (RPC_DENY: the page asks for a path).
                 POST /alive: heartbeat every 15 s (any request with X-CVA-Client counts).
                 POST /audio {on}: spoken replies on this phone (else on the Mac).
  voice chat     POST /mic {on}: hands-free voice chat on the phone; the Mac mic pauses meanwhile
                 (Engine.set_phone_mic) and comes back when the phone stops, vanishes (no audio or
                 heartbeat for MIC_IDLE_S) or the server stops. POST /audio/in?fmt=i16|ulaw: ~200 ms
                 chunks of the phone's mic (16 kHz mono), into the same VAD / smart end of turn / speech
                 recognition as the Mac mic; an empty POST = "still here" (the page sends no mic audio
                 while a reply plays on the phone). 409 = this page isn't in voice chat (any more).
  speech         the TTS sends PCM to a local TCP sink (below); it is cut into short clips (first 1.2 s,
                 then 4 s), encoded to AAC with macOS's afconvert (WAV if that fails), and announced as
                 `{"type": "speech", "url": "/clip/<id>"}` events. The phone fetches and plays them; audio
                 never goes through the event stream. With audio off on every phone, speech stays on
                 the Mac's speakers.

TTS sink (local only): a TCP listener on 127.0.0.1:<random port>. Frames are a 4-byte little-endian
unsigned length followed by that many bytes of float32 mono 24 kHz PCM. Length 0 = stop (drop what is
queued), length 0xFFFFFFFF = end of utterance. Client: tts/remote_sink.py (RemoteSink).
"""

import asyncio
import collections
import hmac
import json
import logging
import os
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.cookies import SimpleCookie
from urllib.parse import parse_qs

import numpy as np

from paths import ICON_PNG as ICON, UI_DIR

COOKIE = "va_phone"
STOP_LEN, END_LEN = 0, 0xFFFFFFFF
MAX_FRAME = 8 * 1024 * 1024
MAX_RPC_POST = 48 * 1024 * 1024     # a message with a few photos (base64)
MAX_JSON_POST = 256 * 1024
MAX_MIC_POST = 64 * 1024            # ~2 s of int16 16 kHz (the page sends ~200 ms at a time)
TTS_SR = 24000
MIC_SR = 16000
SLOW_REQUEST_S = 1.0        # log requests slower than this
BACKLOG_WARN = 200          # log when a phone's stream queue grows past this (slow or dead link)
KEEPALIVE_S = 15.0          # an idle stream gets `event: ping` this often
HEARTBEAT_DEAD_S = 45.0     # a page that sent nothing (POST /alive every 15 s) for this long is gone
WRITE_STALL_S = 30.0        # ... and so is a stream whose writes are stuck this long without heartbeats
RING_EVENTS, RING_BYTES = 2000, 4 * 1024 * 1024    # recent events kept for phones that reconnect
BIG_EVENT = 48 * 1024       # bigger events go by URL (/big/<id>, gzipped) instead of down the stream
BIGS_KEPT, BIGS_BYTES = 32, 64 * 1024 * 1024
MIC_IDLE_S = 10.0           # phone voice chat ends when the page sent no audio (or keep-alive) this long
CLIP_FIRST_S, CLIP_S = 1.2, 4.0   # speech clip lengths: the first short, so playback starts quickly
CLIPS_KEPT = 64
PHONE_ROUTES = ("/rpc", "/mic", "/audio/in", "/audio", "/alive")    # POST
# Api methods the phone can't call: native Mac dialogs (nobody may be at the Mac to answer them; the
# page asks for a folder path instead). Everything else in the Mac window works from the phone.
RPC_DENY = frozenset({"choose_folder", "wizard_pick_folder"})
UI_FILES = ("index.html", "follow.js", "update.js", "agents.js", "library.js", "models.js", "wizard.js",
            "phone_bridge.js")
RESYNC = "event: resync\ndata: {}\n\n"            # "you missed too much: reload the state"
RESYNC_BODY = '{"type":"_resync"}'                 # the same, inside the stream (an event couldn't be sent)
MU = 255.0


def rpc_allowed(api, name: str) -> bool:
    """11.1a: may the phone call Api.<name>?"""
    return (isinstance(name, str) and name.isidentifier() and not name.startswith("_")
            and name not in RPC_DENY and callable(getattr(api, name, None)))


def ulaw_decode(b: bytes) -> np.ndarray:
    """8-bit mu-law (continuous companding, mu = 255; phone_bridge.js encodes) -> float32."""
    y = np.frombuffer(b, dtype=np.uint8).astype(np.float32) / 127.5 - 1.0
    return (np.sign(y) * (np.power(1.0 + MU, np.abs(y)) - 1.0) / MU).astype(np.float32)


def phone_page() -> str:
    """index.html for a phone: the bridge loads first (it defines window.pywebview and window.__PHONE
    before the UI's own scripts run), plus home-screen meta."""
    html = (UI_DIR / "index.html").read_text()
    head = ('<script src="phone_bridge.js"></script>\n'
            '<link rel="manifest" href="/manifest.webmanifest">\n<link rel="apple-touch-icon" href="/icon.png">\n'
            '<meta name="apple-mobile-web-app-capable" content="yes">\n'
            '<meta name="mobile-web-app-capable" content="yes">\n'
            '<meta name="apple-mobile-web-app-title" content="CVA">\n'
            '<meta name="apple-mobile-web-app-status-bar-style" content="default">\n')
    html = html.replace('<html lang="en">', '<html lang="en" class="phone">', 1)
    return html.replace('<meta charset="utf-8">\n', '<meta charset="utf-8">\n' + head, 1)


def _log(msg: str):
    """One concise line in CVA.log (stderr), prefixed "phone:"."""
    print(f"phone: {msg}", file=sys.stderr, flush=True)


def _peer(scope) -> str:
    c = scope.get("client")
    return c[0] if c else "?"


class _QuietStalled(logging.Filter):
    """uvicorn logs an error when an app returns mid-response; the SSE handler does that on purpose to
    drop a dead phone's connection (and logs its own line)."""

    def filter(self, record):
        return "returned without completing response" not in str(record.msg)


logging.getLogger("uvicorn.error").addFilter(_QuietStalled())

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


def encode_clip(pcm: np.ndarray) -> tuple:
    """float32 mono 24 kHz -> (AAC in .m4a, "audio/mp4") via macOS's afconvert: ~12x smaller than WAV
    and played natively by Safari. Falls back to 16-bit WAV."""
    i16 = (np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with tempfile.TemporaryDirectory(prefix="cva-clip-") as d:
        src, dst = os.path.join(d, "a.wav"), os.path.join(d, "a.m4a")
        with wave.open(src, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(TTS_SR)
            w.writeframes(i16)
        try:
            r = subprocess.run(["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", "-b", "48000", src, dst],
                               capture_output=True, timeout=10)
            if r.returncode == 0 and os.path.getsize(dst) > 0:
                with open(dst, "rb") as f:
                    return f.read(), "audio/mp4"
        except (OSError, subprocess.TimeoutExpired):
            pass
        with open(src, "rb") as f:
            return f.read(), "audio/wav"


class _Stream:
    """One open /events response. `cid` is the page's id (?cid=)."""

    def __init__(self, cid, peer, loop):
        self.cid, self.peer, self.loop = cid, peer, loop
        self.q: asyncio.Queue = asyncio.Queue()
        self.t_open = time.monotonic()
        self.why = None           # why the server ended it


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
        self._streams: list = []    # [_Stream]
        self._pages: dict = {}      # page id (cid) -> {"seen": monotonic, "audio": bool}
        # every event gets an SSE id "<boot>-<seq>"; a reconnecting page gets what it missed from the
        # ring, or `event: resync` when the ring can't cover it
        self._boot = secrets.token_hex(3)
        self._seq = 0
        self._ring: collections.deque = collections.deque()    # (seq, data)
        self._ring_bytes = 0
        self._lock = threading.Lock()
        self._bigs: collections.OrderedDict = collections.OrderedDict()    # id -> gzip-able JSON bytes
        self._bigs_bytes = 0
        self._mic_owner = None       # the page (cid) in hands-free voice chat, and when it last sent audio
        self._mic_seen = 0.0
        self._in_request = threading.local()    # set while an /rpc call runs (see apply_settings)
        self._sink_sock = None
        self.sink_port = None
        self._clips: collections.OrderedDict = collections.OrderedDict()   # id -> (bytes, mime)
        self._ts_all: list = []      # every Tailscale address on the Mac (2+ = two Tailscale clients)
        self._rids: collections.OrderedDict = collections.OrderedDict()   # recent request ids (retries)
        self._auth_logged: dict = {}  # ip -> last time a refused request was logged (one line a minute)
        threading.Thread(target=self._mic_watch, daemon=True, name="phone-mic-watch").start()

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
        """Start, stop or restart to match the phone_* settings (call after they change). 11.1a: when the
        phone itself changed them (an /rpc call), the restart waits until its answer has gone out (a
        server can't stop itself from inside one of its own requests)."""
        if getattr(self._in_request, "on", False):
            def later():
                time.sleep(0.5)
                try:
                    self.apply_settings()
                except Exception as e:
                    _log(f"applying the phone settings failed: {type(e).__name__}: {e}")
            threading.Thread(target=later, daemon=True, name="phone-apply").start()
            return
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
        self.release_mic("the phone server stopped")
        with self._lock:
            streams, self._streams = self._streams, []
        for st in streams:
            st.why = "server stopping"
            self._put(st, None)
        self._pages.clear()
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

    # ------------------------------------------------------------ events out (any thread)

    def _put(self, st, item):
        q = st.q

        def put():
            n = q.qsize()
            if n == BACKLOG_WARN:
                _log(f"event stream from {st.peer} has {n} events queued (slow or dead link)")
            if item is None or n < 2000:   # a stalled client drops events, never blocks
                q.put_nowait(item)
            elif n == 2000:
                _log(f"event stream from {st.peer} is 2000 events behind: dropping events for it")
        try:
            st.loop.call_soon_threadsafe(put)
        except RuntimeError:   # loop closed
            pass

    def broadcast(self, ev: dict):
        """One engine event (from main.py's emit) -> the phones, as the Mac window gets it. Kept in the ring
        (even with no phone connected, so a phone that drops mid-reply gets the rest)."""
        if not self.running() or not isinstance(ev, dict):
            return
        t = ev.get("type")
        if t == "level":           # ~12 a second; the phone shows its own mic level
            return
        try:
            body = json.dumps(ev, separators=(",", ":"), default=str)
        except Exception as e:     # e.g. a dict changed size while another thread wrote to it
            _log(f"event {t} not sent: {type(e).__name__}: {e}")
            if t in ("chat", "message", "message_update", "settings"):
                self._emit_body(RESYNC_BODY)
            return
        if len(body) > BIG_EVENT:
            body = self._big(body, t)
        self._emit_body(body)

    def _big(self, body: str, kind) -> str:
        bid = secrets.token_hex(6)
        data = body.encode()
        with self._lock:
            self._bigs[bid] = data
            self._bigs_bytes += len(data)
            while len(self._bigs) > BIGS_KEPT or self._bigs_bytes > BIGS_BYTES:
                self._bigs_bytes -= len(self._bigs.popitem(last=False)[1])
        return json.dumps({"type": "_big", "url": f"/big/{bid}", "of": kind, "size": len(data)})

    def _emit(self, out: dict):
        self._emit_body(json.dumps(out, separators=(",", ":")))

    def _emit_body(self, body: str):
        with self._lock:      # ids, ring order and queue order must agree
            self._seq += 1
            data = f"id: {self._boot}-{self._seq}\ndata: {body}\n\n"
            self._ring.append((self._seq, data))
            self._ring_bytes += len(data)
            while len(self._ring) > RING_EVENTS or self._ring_bytes > RING_BYTES:
                self._ring_bytes -= len(self._ring.popleft()[1])
            for st in self._streams:
                self._put(st, data)

    def _missed(self, last: str):
        """Events after id `last` (lock held): a list, or None when the ring can't cover the gap."""
        boot, _, n = (last or "").partition("-")
        if boot != self._boot or not n.isdigit():
            return None
        n = int(n)
        if n >= self._seq:
            return []
        if not self._ring or self._ring[0][0] > n + 1:
            return None
        return [d for s, d in self._ring if s > n]

    # ------------------------------------------------------------ speech: TTS sink -> short clips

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
        buf, n_clips = [], 0

        def flush():
            nonlocal buf, n_clips
            if buf:
                pcm, buf = np.concatenate(buf), []
                self._add_clip(pcm, n_clips == 0)
                n_clips += 1
        with conn:
            while True:
                try:
                    head = _recv_exact(conn, 4)
                    if head is None:
                        flush()
                        return
                    (n,) = struct.unpack("<I", head)
                    if n == STOP_LEN:
                        buf, n_clips = [], 0
                        self._emit({"type": "speech_stop"})
                        continue
                    if n == END_LEN:
                        flush()
                        n_clips = 0
                        self._emit({"type": "speech_end"})
                        continue
                    if n > MAX_FRAME:
                        return
                    body = _recv_exact(conn, n)
                    if body is None:
                        return
                    buf.append(np.frombuffer(body[: len(body) // 4 * 4], dtype="<f4"))
                    if sum(len(b) for b in buf) / TTS_SR >= (CLIP_FIRST_S if n_clips == 0 else CLIP_S):
                        flush()
                except OSError:
                    return

    def _add_clip(self, pcm: np.ndarray, first: bool):
        data, mime = encode_clip(pcm)
        cid = secrets.token_hex(6)
        with self._lock:
            self._clips[cid] = (data, mime)
            while len(self._clips) > CLIPS_KEPT:
                self._clips.popitem(last=False)
        self._emit({"type": "speech", "url": f"/clip/{cid}", "dur": round(len(pcm) / TTS_SR, 2),
                    "first": first, "t": time.time()})

    def _audio_pages(self) -> bool:
        with self._lock:
            open_cids = {st.cid for st in self._streams if st.cid}
        return any(p.get("audio") for c, p in list(self._pages.items()) if c in open_cids)

    def _update_sink_file(self):
        """A phone with audio on -> the phone sink; else the echo-cancelling engine's sink (4.9); else none."""
        import aec

        path = getattr(self.engine, "sink_file", None)
        if not path:
            return
        phone = self.sink_port if (self.sink_port and self._audio_pages()) else None
        aec.write_sink_file(path, aec.sink_target(phone, getattr(self.engine, "aec_sink_port", None)))

    # ------------------------------------------------------------ 11.1a: hands-free voice chat on the phone

    def set_mic(self, cid: str, on: bool, peer: str = "?") -> bool:
        """POST /mic: start/stop this page's voice chat (one phone at a time: a newer one takes over)."""
        e = self.engine
        if on:
            if not cid:
                return False
            ok = bool(e.set_phone_mic(True, why=f"phone {peer}"))
            if ok:
                if self._mic_owner and self._mic_owner != cid:
                    _log(f"voice chat moved to another page ({peer})")
                self._mic_owner, self._mic_seen = cid, time.monotonic()
            return ok
        if self._mic_owner in (None, cid):
            self._mic_owner = None
            if getattr(e, "phone_mic", False):
                e.set_phone_mic(False, why="the phone stopped")
        return False

    def mic_audio(self, cid: str, audio) -> bool:
        """POST /audio/in: False = this page isn't in voice chat (any more)."""
        if not cid or cid != self._mic_owner or not getattr(self.engine, "phone_mic", False):
            return False
        self._mic_seen = time.monotonic()
        if audio is not None and len(audio):
            return bool(self.engine.phone_audio(audio))
        return True

    def release_mic(self, why: str):
        if self._mic_owner is None:
            return
        self._mic_owner = None
        try:
            if getattr(self.engine, "phone_mic", False):
                _log(f"voice chat ended: {why}; the Mac mic resumes if it was on")
                self.engine.set_phone_mic(False, why=why)
        except Exception as e:
            _log(f"ending voice chat failed: {type(e).__name__}: {e}")

    def _mic_watch(self):
        """The phone vanished mid voice chat (locked, out of range, page closed): give the mic back."""
        while True:
            time.sleep(1.0)
            owner = self._mic_owner
            if owner is None:
                continue
            if not getattr(self.engine, "phone_mic", False):    # ended on the Mac (its mic button, typing)
                self._mic_owner = None
                continue
            now = time.monotonic()
            page = self._pages.get(owner) or {}
            if now - self._mic_seen > MIC_IDLE_S:
                self.release_mic(f"no audio from the phone for {MIC_IDLE_S:.0f} s")
            elif now - page.get("seen", now) > HEARTBEAT_DEAD_S:
                self.release_mic("the phone stopped sending heartbeats")

    # ------------------------------------------------------------ the web app

    def _authed(self, scope) -> tuple:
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
        from starlette.middleware.gzip import GZipMiddleware
        from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
        from starlette.routing import Route

        server = self

        async def index(_request):
            return HTMLResponse(phone_page(), headers={"Cache-Control": "no-store"})

        async def ui_file(request):
            name = request.path_params["name"]
            if name not in UI_FILES or not name.endswith(".js"):
                return Response("not found", status_code=404)
            return Response((UI_DIR / name).read_bytes(), media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

        async def sw(_request):      # an old (1.7.0) service worker: unregister itself, never intercept
            return Response("self.addEventListener('install', () => self.skipWaiting());\n"
                            "self.addEventListener('activate', (e) => e.waitUntil(self.registration.unregister()));\n",
                            media_type="text/javascript", headers={"Cache-Control": "no-store"})

        async def big(request):
            with server._lock:
                b = server._bigs.get(request.path_params["bid"])
            if b is None:
                return Response("gone", status_code=404)
            return Response(b, media_type="application/json", headers={"Cache-Control": "no-store"})

        async def manifest(_request):
            # iOS home-screen apps get their own cookie jar, so the start URL carries the token
            # (this file is only served to requests that already have it).
            tok = server.settings.get("phone_token") or ""
            return JSONResponse({
                "name": "CVA – Claude Code Voice Agent", "short_name": "CVA", "display": "standalone",
                "start_url": f"/?token={tok}", "scope": "/", "background_color": "#F7F6F2",
                "theme_color": "#F7F6F2", "id": "/",
                "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                          {"src": "/icon.png", "sizes": "192x192", "type": "image/png"}],
            }, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})

        async def icon(_request):
            return FileResponse(ICON, headers={"Cache-Control": "max-age=86400"})

        async def clip(request):
            with server._lock:
                c = server._clips.get(request.path_params["cid"])
            if not c:
                return Response("gone", status_code=404)
            return Response(c[0], media_type=c[1], headers={"Cache-Control": "private, max-age=600"})

        async def body_json(request, limit=MAX_JSON_POST) -> dict:
            raw = await request.body()
            if len(raw) > limit:
                raise ValueError("too big")
            d = json.loads(raw or b"{}")
            if not isinstance(d, dict):
                raise ValueError("not an object")
            return d

        async def rpc(request):
            try:
                body = await body_json(request, MAX_RPC_POST)
                method, args = body.get("method"), body.get("args") or []
                rid = str(body.get("rid") or "")[:80]
                if not isinstance(args, list):
                    raise ValueError
            except Exception:
                return JSONResponse({"error": "bad request"}, status_code=400)
            if rid and rid in server._rids:
                # the page retried a call whose answer it never got (the link dropped): answer it from the
                # first try instead of running it again (no double-sent messages)
                _log(f"rpc {method} retried by the phone: answering from the first try")
                try:
                    status, payload = await asyncio.wait_for(asyncio.shield(server._rids[rid]), 120)
                except Exception:
                    return JSONResponse({"error": "the first try didn't finish"}, status_code=503)
                return JSONResponse(payload, status_code=status)
            fut = asyncio.get_running_loop().create_future()
            if rid:
                server._rids[rid] = fut
                while len(server._rids) > 500:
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
            if not rpc_allowed(server.api, method):
                return 403, {"error": f"{method} can't be used from the phone"}
            fn = getattr(server.api, method)

            def run():
                server._in_request.on = True
                try:
                    return fn(*args)
                finally:
                    server._in_request.on = False
            t0 = time.monotonic()
            try:
                result = await run_in_threadpool(run)
            except Exception as e:
                _log(f"rpc {method} failed: {type(e).__name__}: {e}")
                return 500, {"error": str(e)}
            took = time.monotonic() - t0
            if took > SLOW_REQUEST_S:
                _log(f"rpc {method} took {took:.1f} s on the Mac")
            try:
                json.dumps(result)
            except (TypeError, ValueError):
                result = json.loads(json.dumps(result, default=str))
            return 200, {"result": result}

        async def action(request):
            path = request.url.path
            cid = request.headers.get("x-cva-client", "")[:64]
            if path == "/alive":
                return Response(status_code=204)
            if path == "/audio/in":
                raw = await request.body()
                if len(raw) > MAX_MIC_POST:
                    return JSONResponse({"error": "too big"}, status_code=413)
                fmt = request.query_params.get("fmt", "i16")
                if fmt == "ulaw":
                    audio = ulaw_decode(raw)
                else:
                    audio = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
                ok = await run_in_threadpool(server.mic_audio, cid, audio)
                return Response(status_code=204 if ok else 409)
            try:
                d = await body_json(request)
            except Exception:
                return JSONResponse({"error": "bad request"}, status_code=400)
            if path == "/audio":
                if cid:
                    server._pages.setdefault(cid, {})["audio"] = bool(d.get("on"))
                    server._update_sink_file()
                return Response(status_code=204)
            if path == "/mic":
                on = await run_in_threadpool(server.set_mic, cid, bool(d.get("on")), _peer(request.scope))
                return JSONResponse({"on": on})
            return JSONResponse({"error": "not found"}, status_code=404)

        routes = [
            Route("/", index),
            Route("/sw.js", sw),
            Route("/manifest.webmanifest", manifest),
            Route("/icon.png", icon),
            Route("/clip/{cid}", clip),
            Route("/big/{bid}", big),
            Route("/rpc", rpc, methods=["POST"]),
            *[Route(p, action, methods=["POST"]) for p in PHONE_ROUTES if p != "/rpc"],
            Route("/{name}", ui_file),
        ]
        # the page and JSON answers are gzipped; the event stream doesn't go through this
        inner = GZipMiddleware(Starlette(routes=routes), minimum_size=1024, compresslevel=5)

        async def sse(scope, receive, send):
            """GET /events. A bare ASGI app (not StreamingResponse) so it can tell a phone that
            vanished (no FIN: screen locked, Wi-Fi -> cellular, Tailscale path change) from a slow one:
            a stream whose page sent nothing for HEARTBEAT_DEAD_S is closed, and a newer stream from the
            same page (same cid) replaces the old one at once."""
            qs = parse_qs(scope.get("query_string", b"").decode("latin-1"))
            cid = (qs.get("cid") or [""])[0][:64] or None
            last = ""
            for k, v in scope.get("headers", []):
                if k == b"last-event-id" and v:       # the browser's own reconnect
                    last = v.decode("latin-1")
            last = last or (qs.get("last") or [""])[0]
            loop = asyncio.get_running_loop()
            st = _Stream(cid, _peer(scope), loop)
            if cid:
                page = server._pages.setdefault(cid, {})
                page["seen"] = time.monotonic()
                if (qs.get("audio") or [""])[0] in ("0", "1"):
                    page["audio"] = qs["audio"][0] == "1"
                if len(server._pages) > 200:        # forget pages not seen for an hour
                    for k in [k for k, p in list(server._pages.items())
                              if time.monotonic() - p.get("seen", 0) > 3600]:
                        server._pages.pop(k, None)
            with server._lock:
                old = [o for o in server._streams if cid and o.cid == cid]
                for o in old:
                    server._streams.remove(o)
                    o.why = "replaced by a newer stream from the same page"
                missed = server._missed(last) if last else None
                for d in missed or []:
                    st.q.put_nowait(d)
                server._streams.append(st)
                seq, n_open = server._seq, len(server._streams)
            for o in old:
                server._put(o, None)
            # a new page loads the state itself (get_state); one that missed too much is told to reload it.
            # Either way the id tells the page where the stream starts.
            first = None if missed is not None else \
                f"id: {server._boot}-{seq}\nevent: {'resync' if last else 'hello'}\ndata: {{}}\n\n"
            server._update_sink_file()
            how = (f"replayed {len(missed)}" if missed is not None else
                   ("missed too much: resync" if last else "new page"))
            _log(f"+ events from {st.peer}{' (replaces a stale one)' if old else ''}, {how} ({n_open} open)")

            async def listen():
                while (await receive())["type"] != "http.disconnect":
                    pass
                st.why = st.why or "client went away"
                st.q.put_nowait(None)
            listener = loop.create_task(listen())

            def stale():
                p = server._pages.get(cid) if cid else None
                return not p or time.monotonic() - p.get("seen", 0) > HEARTBEAT_DEAD_S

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
                await write(b"retry: 2000\n" + (first or ": hello\n\n").encode())
                last_check = time.monotonic()
                while True:
                    try:
                        item = await asyncio.wait_for(st.q.get(), server.KEEPALIVE)
                    except asyncio.TimeoutError:
                        item = "event: ping\ndata: {}\n\n"
                    if item is None:
                        st.why = st.why or "server closed it"
                        break
                    now = time.monotonic()
                    if now - last_check >= server.KEEPALIVE:
                        last_check = now
                        if cid and stale():
                            st.why = f"no heartbeat for {HEARTBEAT_DEAD_S:.0f} s (phone gone)"
                            break
                    await write(item.encode())
            except asyncio.TimeoutError:
                stalled = True
            except OSError:
                st.why = st.why or "connection error"
            finally:
                listener.cancel()
                with server._lock:
                    if st in server._streams:
                        server._streams.remove(st)
                server._update_sink_file()
                _log(f"- events from {st.peer} after {time.monotonic() - st.t_open:.0f} s ({st.why})")
            if not stalled and st.why != "client went away":
                try:   # end the response properly; a stuck one is dropped (uvicorn closes the socket)
                    await asyncio.wait_for(send({"type": "http.response.body", "body": b"", "more_body": False}), 2)
                except (asyncio.TimeoutError, OSError):
                    pass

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
                    server._pages.setdefault(v.decode("latin-1")[:64], {})["seen"] = time.monotonic()
            if path == "/events":
                return await sse(scope, receive, send)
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
