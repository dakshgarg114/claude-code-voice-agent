"""Phone access: a small web page (app/ui/phone.html) that CVA streams its chat to.

Security (6.5): settings["phone_network"] picks where it listens: "local" = 127.0.0.1 only (for
`tailscale serve`), "tailscale" (the default) = 127.0.0.1 plus the Mac's Tailscale address (100.x, so
only devices on your tailnet can reach it), "lan" = every interface (0.0.0.0: anyone on the Wi-Fi who
has the link; clearly warned in Settings). EVERY request needs the token (settings["phone_token"]):
`?token=` on the first load, then an HttpOnly SameSite=Strict cookie. The token is required on
localhost too. Anyone with it can chat with this Mac's agent (but can't change settings: the phone has
no settings API at all).

Design (2026-12, "just stream to the page"; see docs/dev-history/PROGRESS.md "Phone connectivity"):
  Mac -> phone   GET /events  ONE Server-Sent Events stream of compact chat events, each with an id
                 "<boot>-<seq>". A fresh page gets a `snapshot` first (the open chat's last messages,
                 the chat list, open prompts). On reconnect the browser sends Last-Event-ID and gets
                 only what it missed from a bounded ring; if that's gone, a new snapshot. `event: ping`
                 every 15 s (the page's watchdog needs to see it; SSE comments are invisible to JS).
  phone -> Mac   plain POSTs that return at once (202); the work runs on one worker thread:
                 /send {text}, /stop, /chat {id | new}, /answer {id, answer}, /voice (a recorded clip,
                 int16 mono 16 kHz, transcribed on the Mac and sent like speech), /audio {on},
                 /alive (heartbeat every 15 s). A request id (rid) makes a retried POST run once.
  speech         the TTS sends PCM to a local TCP sink (below); it is cut into short clips (first 1.2 s,
                 then 4 s), encoded to AAC with macOS's afconvert (WAV if that fails), and announced as
                 `{"type": "speech", "url": "/clip/<id>"}`. The phone fetches and plays them; audio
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
import queue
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
MAX_VOICE_POST = 4 * 1024 * 1024    # ~2 minutes of int16 16 kHz
MAX_JSON_POST = 256 * 1024
TTS_SR = 24000
SLOW_REQUEST_S = 1.0        # log requests (and jobs) slower than this
BACKLOG_WARN = 200          # log when a phone's stream queue grows past this (slow or dead link)
KEEPALIVE_S = 15.0          # an idle stream gets `event: ping` this often
HEARTBEAT_DEAD_S = 45.0     # a page that sent nothing (POST /alive every 15 s) for this long is gone
WRITE_STALL_S = 30.0        # ... and so is a stream whose writes are stuck this long without heartbeats
RING_EVENTS, RING_BYTES = 1000, 2 * 1024 * 1024    # recent events kept for phones that reconnect
SNAPSHOT_MESSAGES = 60      # messages of the open chat in a snapshot (older ones stay on the Mac)
MAX_TEXT = 100_000          # a longer message is cut in the phone's copy
CLIP_FIRST_S, CLIP_S = 1.2, 4.0   # speech clip lengths: the first short, so playback starts quickly
CLIPS_KEPT = 64
PHONE_ACTIONS = ("/send", "/stop", "/chat", "/answer", "/voice", "/audio", "/alive")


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


# ---------------------------------------------------------------- what the phone gets

def compact_message(m: dict, i) -> dict | None:
    """The phone's copy of a chat message (None = not shown: hidden, a duplicate of speech)."""
    if not isinstance(m, dict) or m.get("hidden") or m.get("dup"):
        return None
    kind = m.get("kind") or "text"
    text = str(m.get("text") or "")
    out = {"i": i, "role": m.get("role"), "kind": kind, "t": m.get("t")}
    if kind == "tool":
        out.update(text=text[:200], done=bool(m.get("done")), error=bool(m.get("error")))
    else:
        out["text"] = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n\n… (cut here: the rest is on the Mac)"
    if m.get("via"):
        out["via"] = m.get("via")
    if m.get("images"):
        out["images"] = len(m["images"])
    return out


def compact_chats(chats) -> list:
    out = []
    for c in (chats or [])[:30]:
        out.append({"id": c.get("id"), "title": c.get("title") or "Chat", "busy": bool(c.get("busy")),
                    "unread": int(c.get("unread") or 0), "updated": c.get("updated")})
    return out


def convert_event(ev: dict):
    """An engine event -> the phone's event (a dict), "snapshot" (send a fresh snapshot), or None
    (not for the phone: settings, usage, agents, mic levels, ...)."""
    t = ev.get("type")
    if t == "message":
        m = compact_message(ev.get("message"), ev.get("index"))
        return {"type": "message", "chat_id": ev.get("chat_id"), "m": m} if m else None
    if t == "message_update":
        m = compact_message(ev.get("message"), ev.get("index")) or {"i": ev.get("index"), "gone": True}
        return {"type": "message", "chat_id": ev.get("chat_id"), "m": m}
    if t == "status":
        return {"type": "status", "state": ev.get("state"), "busy": bool(ev.get("busy")),
                "detail": ev.get("detail") if isinstance(ev.get("detail"), str) else None}
    if t == "chat":
        return "snapshot"
    if t == "chats":
        return {"type": "chats", "chats": compact_chats(ev.get("chats"))}
    if t == "turn_done":
        out = {"type": "turn_done", "chat_id": ev.get("chat_id")}
        if ev.get("chats") is not None:
            out["chats"] = compact_chats(ev.get("chats"))
        return out
    if t == "chat_activity":
        return {"type": "chat_activity", "chat_id": ev.get("chat_id"), "busy": bool(ev.get("busy")),
                "unread": int(ev.get("unread") or 0)}
    if t == "chat_title":
        return {"type": "chat_title", "chat_id": ev.get("chat_id"), "title": ev.get("title")}
    if t == "prompt":
        return {"type": "prompt", "prompt": ev.get("prompt")}
    if t == "prompt_done":
        return {"type": "prompt_done", "id": ev.get("id")}
    if t in ("error", "toast"):
        return {"type": t, "text": str(ev.get("text") or "")[:2000], "title": ev.get("title")}
    return None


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
        # ring, or a fresh snapshot when the ring can't cover it
        self._boot = secrets.token_hex(3)
        self._seq = 0
        self._ring: collections.deque = collections.deque()    # (seq, data)
        self._ring_bytes = 0
        self._last_status = None
        self._lock = threading.Lock()
        self._sink_sock = None
        self.sink_port = None
        self._clips: collections.OrderedDict = collections.OrderedDict()   # id -> (bytes, mime)
        self._ts_all: list = []      # every Tailscale address on the Mac (2+ = two Tailscale clients)
        self._rids: collections.OrderedDict = collections.OrderedDict()   # recent request ids (retries)
        self._auth_logged: dict = {}  # ip -> last time a refused request was logged (one line a minute)
        self._jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._worker, daemon=True, name="phone-jobs").start()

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

    def snapshot(self) -> dict:
        """The open chat's last messages, the chat list and open prompts: what a page needs to draw
        itself (no full history)."""
        e = self.engine
        chat = getattr(e, "chat", None) or {}
        msgs = list(chat.get("messages") or [])
        start = max(0, len(msgs) - SNAPSHOT_MESSAGES)
        items = [c for c in (compact_message(msgs[i], i) for i in range(start, len(msgs))) if c]
        try:
            chats = compact_chats(e.list_chats())
        except Exception:
            chats = []
        try:
            prompts = [p["data"] for p in e.prompts.values()]
        except Exception:
            prompts = []
        busy = getattr(e, "_shown_busy", None)
        return {"type": "snapshot", "chat": {"id": chat.get("id"), "title": chat.get("title") or "New chat"},
                "messages": items, "earlier": start, "busy": bool(busy()) if callable(busy) else False,
                "state": getattr(e, "_state", None), "chats": chats, "prompts": prompts,
                "models_ready": bool(getattr(e, "models_ready", True))}

    def broadcast(self, ev: dict):
        """One engine event (from main.py's emit) -> the phones. Converted to a compact phone event and
        kept in the ring (even with no phone connected, so a phone that drops mid-reply gets the rest)."""
        if not self.running():
            return
        out = convert_event(ev)
        if out is None:
            return
        if out == "snapshot":
            try:
                out = self.snapshot()
            except Exception as e:
                _log(f"snapshot failed: {type(e).__name__}: {e}")
                return
        elif out["type"] == "status":
            key = (out["state"], out["busy"], out["detail"])
            if key == self._last_status:
                return
            self._last_status = key
        if "_t" in ev:                      # tests/phone_soak.py: when the engine emitted it
            out = {**out, "_t": ev["_t"]}
        self._emit(out)

    def _emit(self, out: dict):
        body = json.dumps(out, separators=(",", ":"))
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

    # ------------------------------------------------------------ phone -> Mac: one worker thread

    def _worker(self):
        while True:
            label, fn, args = self._jobs.get()
            t0 = time.monotonic()
            try:
                fn(*args)
            except Exception as e:
                _log(f"{label} failed: {type(e).__name__}: {e}")
                self._emit({"type": "error", "text": f"The Mac couldn't do that ({label}): {e}", "title": None})
            took = time.monotonic() - t0
            if took > SLOW_REQUEST_S:
                _log(f"{label} took {took:.1f} s on the Mac")

    def _job(self, label, fn, *args):
        self._jobs.put((label, fn, args))

    def _voice(self, audio: np.ndarray):
        fn = getattr(self.engine, "voice_clip", None)
        text = fn(audio) if fn else None
        self._emit({"type": "voice", "text": text or ""})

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
        from starlette.middleware.gzip import GZipMiddleware
        from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
        from starlette.routing import Route

        server = self

        async def index(_request):
            return HTMLResponse((UI_DIR / "phone.html").read_text(), headers={"Cache-Control": "no-store"})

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

        async def body_json(request) -> dict:
            raw = await request.body()
            if len(raw) > MAX_JSON_POST:
                raise ValueError("too big")
            d = json.loads(raw or b"{}")
            if not isinstance(d, dict):
                raise ValueError("not an object")
            return d

        def seen_rid(rid: str) -> bool:
            """True when this request id was already handled (the phone retried after a lost answer)."""
            if not rid:
                return False
            rid = rid[:80]
            if rid in server._rids:
                return True
            server._rids[rid] = True
            while len(server._rids) > 500:
                server._rids.popitem(last=False)
            return False

        async def action(request):
            path = request.url.path
            try:
                d = {} if path in ("/voice", "/alive") else await body_json(request)
            except Exception:
                return JSONResponse({"error": "bad request"}, status_code=400)
            cid = request.headers.get("x-cva-client", "")[:64]
            if path == "/alive":
                return Response(status_code=204)
            if path == "/audio":
                if cid:
                    server._pages.setdefault(cid, {})["audio"] = bool(d.get("on"))
                    server._update_sink_file()
                return Response(status_code=204)
            rid = str(d.get("rid") or request.query_params.get("rid") or "")
            if seen_rid(rid):
                _log(f"{path} retried by the phone: already done")
                return JSONResponse({"ok": True, "dup": True}, status_code=202)
            e = server.engine
            if path == "/send":
                text = str(d.get("text") or "").strip()
                if not text:
                    return JSONResponse({"error": "empty message"}, status_code=400)
                server._job("send", e.send_text, text[:20000])
            elif path == "/stop":
                server._job("stop", e.stop)
            elif path == "/chat":
                if d.get("new"):
                    server._job("new chat", e.new_chat)
                else:
                    server._job("open chat", e.open_chat, str(d.get("id") or ""))
            elif path == "/answer":
                server._job("answer", e.answer_prompt, str(d.get("id") or ""), d.get("answer"))
            elif path == "/voice":
                raw = await request.body()
                if not raw or len(raw) > MAX_VOICE_POST or len(raw) % 2:
                    return JSONResponse({"error": "bad audio"}, status_code=400)
                audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                server._job("voice message", server._voice, audio)
            return JSONResponse({"ok": True}, status_code=202)

        routes = [
            Route("/", index),
            Route("/manifest.webmanifest", manifest),
            Route("/icon.png", icon),
            Route("/clip/{cid}", clip),
            *[Route(p, action, methods=["POST"]) for p in PHONE_ACTIONS],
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
            first = None
            if missed is None:      # a new page, or one that missed too much: the current state
                try:
                    snap = await loop.run_in_executor(None, server.snapshot)
                    first = f"id: {server._boot}-{seq}\ndata: {json.dumps(snap, separators=(',', ':'))}\n\n"
                except Exception as e:
                    _log(f"snapshot failed: {type(e).__name__}: {e}")
            server._update_sink_file()
            how = (f"replayed {len(missed)}" if missed is not None else
                   ("missed too much: snapshot" if last else "snapshot"))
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
