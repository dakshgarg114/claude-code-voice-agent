"""Item 15: phone web server, tested without a phone, a mic or speakers.

  .venv/bin/python tests/phone_test.py

Starts app/web_server.PhoneServer on a random 127.0.0.1 port with a fake Api/Engine and checks the
token gate, the cookie, the localhost binding, RPC (allowlist + protected settings), event fan-out,
phone mic frames -> engine.feed_remote_audio, and the TTS sink (tts/remote_sink.py) -> /audio/out.
"""

import base64
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tts"))

from remote_sink import RemoteSink  # noqa: E402
from web_server import PhoneServer  # noqa: E402

TOKEN = "test-token-123"


class FakeEngine:
    def __init__(self):
        self.settings = {"phone_enabled": True, "phone_lan": False, "phone_port": 0,
                         "phone_token": TOKEN, "full_access": False, "mute": False}
        self.sink_file = os.path.join(tempfile.gettempdir(), f"voice-agent-phone-test-sink-{os.getpid()}")
        self.fed = []

    def update_settings(self, changes):
        self.settings.update(changes)
        return self.settings

    def feed_remote_audio(self, a):
        self.fed.append(a)


class FakeApi:
    def __init__(self, engine):
        self.e = engine
        self.dialogs = 0

    def get_state(self):
        return {"settings": self.e.settings, "listening": False}

    def update_settings(self, changes):
        return self.e.update_settings(changes)

    def choose_folder(self):
        self.dialogs += 1


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


def rpc(port, method, args, cookie):
    r, data = req(port, "POST", "/rpc", json.dumps({"method": method, "args": args}),
                  {"Content-Type": "application/json", "Cookie": cookie})
    return r.status, json.loads(data)


class SSE:
    """Reads Server-Sent Events from a streaming GET in a background thread."""

    def __init__(self, port, path, cookie):
        self.c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.c.request("GET", path, headers={"Cookie": cookie})
        self.r = self.c.getresponse()
        assert self.r.status == 200, self.r.status
        self.items = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        ev, data = "message", []
        try:
            for raw in self.r:
                line = raw.decode().rstrip("\n")
                if not line:
                    if data:
                        self.items.append((ev, "\n".join(data)))
                    ev, data = "message", []
                elif line.startswith("event: "):
                    ev = line[7:]
                elif line.startswith("data: "):
                    data.append(line[6:])
        except Exception:
            pass

    def wait(self, pred, timeout=5):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            hits = [i for i in self.items if pred(i)]
            if hits:
                return hits
            time.sleep(0.02)
        return []

    def close(self):
        try:
            self.r.close()
            self.c.close()
        except Exception:
            pass


def main():
    eng = FakeEngine()
    api = FakeApi(eng)
    srv = PhoneServer(api, eng)
    ok = True

    def check(name, cond):
        nonlocal ok
        ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name)

    assert srv.start(port=0)
    port = srv.port
    try:
        check("bound to 127.0.0.1 by default", srv.host == "127.0.0.1"
              and srv.server.servers[0].sockets[0].getsockname()[0] == "127.0.0.1")
        check("LAN address refused", _refused_on_lan(port))

        r, _ = req(port, "GET", "/")
        check("403 without token", r.status == 403)
        r, _ = req(port, "GET", "/?token=wrong")
        check("403 with a wrong token", r.status == 403)
        r, body = req(port, "GET", f"/?token={TOKEN}")
        cookie_hdr = r.getheader("Set-Cookie") or ""
        check("200 with token", r.status == 200)
        check("cookie is HttpOnly + SameSite=Strict", "HttpOnly" in cookie_hdr and "SameSite=Strict" in cookie_hdr)
        check("page has bridge, manifest and apple meta", b'<script src="/bridge.js">' in body
              and b"manifest.webmanifest" in body and b"apple-mobile-web-app-capable" in body)
        cookie = cookie_hdr.split(";")[0]
        r, js = req(port, "GET", "/bridge.js", headers={"Cookie": cookie})
        check("cookie works (bridge.js)", r.status == 200 and b"pywebview" in js)
        for path in ("/manifest.webmanifest", "/icon.png", "/sw.js"):
            r, _ = req(port, "GET", path, headers={"Cookie": cookie})
            check(f"{path} served", r.status == 200)
        r, _ = req(port, "GET", "/../engine.py", headers={"Cookie": cookie})
        check("no path escape", r.status in (403, 404))
        r, _ = req(port, "GET", "/sw.js", headers={"Cookie": "va_phone=nope"})
        check("bad cookie refused", r.status == 403)

        st, j = rpc(port, "get_state", [], cookie)
        check("RPC get_state", st == 200 and j["result"]["settings"]["phone_token"] == TOKEN)
        st, j = rpc(port, "choose_folder", [], cookie)
        check("disallowed method refused", st == 403 and api.dialogs == 0)
        st, j = rpc(port, "update_settings",
                    [{"mute": True, "full_access": True, "phone_lan": True, "phone_token": "x"}], cookie)
        check("update_settings strips phone_* and full_access", st == 200 and eng.settings["mute"] is True
              and eng.settings["full_access"] is False and eng.settings["phone_lan"] is False
              and eng.settings["phone_token"] == TOKEN)
        r, _ = req(port, "POST", "/rpc", json.dumps({"method": "get_state", "args": []}),
                   {"Content-Type": "application/json", "Cookie": cookie, "Origin": "https://evil.example"})
        check("cross-origin POST refused", r.status == 403)

        events = SSE(port, "/events", cookie)
        time.sleep(0.2)
        srv.broadcast({"type": "state", "state": "thinking"})
        got = events.wait(lambda i: i[0] == "message" and json.loads(i[1]).get("state") == "thinking")
        check("broadcast event arrives", bool(got))

        audio = (np.sin(np.arange(3200) / 10) * 0.3).astype(np.float32)
        r, _ = req(port, "POST", "/audio/in", audio.tobytes(),
                   {"Content-Type": "application/octet-stream", "Cookie": cookie})
        check("mic frames reach engine.feed_remote_audio", r.status == 200 and len(eng.fed) == 1
              and np.allclose(eng.fed[0], audio))

        check("no sink file without a phone speaker", not os.path.exists(eng.sink_file))
        out = SSE(port, "/audio/out", cookie)
        time.sleep(0.2)
        check("sink file written while a phone listens",
              os.path.exists(eng.sink_file) and open(eng.sink_file).read() == f"127.0.0.1:{srv.sink_port}")
        sink = RemoteSink(eng.sink_file)
        pcm = (np.linspace(-0.5, 0.5, 2400)).astype(np.float32)
        check("RemoteSink sends", sink.send(pcm) and sink.end() and sink.stop())
        got = out.wait(lambda i: i[0] == "ulaw")
        from web_server import ulaw_decode
        recv = ulaw_decode(base64.b64decode(got[0][1])) if got else None
        check("TTS sink -> /audio/out (8-bit mu-law)", recv is not None and len(recv) == 2400
              and np.allclose(recv, pcm, atol=0.02))
        check("TTS sink end + stop events", bool(out.wait(lambda i: i[0] == "end"))
              and bool(out.wait(lambda i: i[0] == "stop")))
        out.close()
        t0 = time.monotonic()
        while os.path.exists(eng.sink_file) and time.monotonic() - t0 < 5:
            time.sleep(0.05)
        check("sink file removed when the phone disconnects", not os.path.exists(eng.sink_file))
        check("RemoteSink is quiet with no phone", sink.send(pcm) is False)
        sink.close()
        events.close()
    finally:
        srv.stop()
    check("server stopped", not srv.running())
    if os.environ.get("CVA_CI"):      # ci: skip (needs the Silero VAD model / torch)
        print("SKIP  Engine.feed_remote_audio -> real Listener VAD (CI: no models)")
    else:
        check("Engine.feed_remote_audio -> real Listener VAD emits an utterance (Mac mic stays closed)",
              _feed_real_listener())
    print("ALL PASS" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)


def _feed_real_listener() -> bool:
    """The real Engine.feed_remote_audio on the real Listener (Silero VAD), fed a WAV."""
    from types import SimpleNamespace

    import soundfile as sf
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    sys.path.insert(0, str(ROOT))
    import voice_agent as va
    from engine import Engine

    got = []
    lis = va.Listener(got.append, 0.6, lambda: False, on_speech_start=lambda: None)
    fake = SimpleNamespace(models_ready=True, listener=lis)
    a, sr = sf.read(ROOT / "tests" / "two_part_question.wav", dtype="float32")
    if a.ndim > 1:
        a = a.mean(axis=1)
    if sr != va.SR:
        x = np.linspace(0, len(a), int(len(a) * va.SR / sr), endpoint=False)
        a = np.interp(x, np.arange(len(a)), a).astype(np.float32)
    a = np.concatenate([a, np.zeros(va.SR * 2, np.float32)])
    for i in range(0, len(a), 3200):              # 200 ms posts, like the phone
        Engine.feed_remote_audio(fake, a[i:i + 3200])
    t0 = time.monotonic()
    while not got and time.monotonic() - t0 < 20:
        time.sleep(0.05)
    return bool(got) and lis.stream is None


def _refused_on_lan(port) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
    except OSError:
        return True   # no LAN interface: nothing to reach
    try:
        socket.create_connection((ip, port), timeout=1).close()
        return False
    except OSError:
        return True


if __name__ == "__main__":
    main()
