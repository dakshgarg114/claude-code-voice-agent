"""Phone web server (app/web_server.py), tested without a phone, a mic or speakers.

  .venv/bin/python tests/phone_test.py

Starts PhoneServer on a random 127.0.0.1 port with a fake Engine and checks the token gate, the
cookie, the localhost binding, the page, the event stream (snapshot first, compact events), the
phone's POST actions (fast 202s, the work done on the worker), and the TTS sink -> short speech clips
fetched by URL. Helpers here are reused by phone_link_test.py.
"""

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
        self.chat = {"id": "c1", "title": "First chat", "messages": [
            {"role": "user", "kind": "text", "text": "hi"},
            {"role": "assistant", "kind": "tool", "text": "Terminal: ls", "output": "x" * 5000, "done": True},
            {"role": "assistant", "kind": "text", "text": "hidden", "hidden": True},
            {"role": "assistant", "kind": "speech", "text": "Hello there"}]}
        self.prompts = {}
        self.models_ready = True
        self._state = "idle"
        self.calls = []
        self.voice_text = "hello from the phone"

    def _shown_busy(self):
        return False

    def list_chats(self):
        return [{"id": "c1", "title": "First chat", "updated": 1, "cwd": "/tmp"},
                {"id": "c2", "title": "Second", "updated": 0, "cwd": "/tmp", "busy": True, "unread": 2}]

    def update_settings(self, changes):
        self.settings.update(changes)
        return self.settings

    def send_text(self, text, images=None):
        self.calls.append(("send", text))

    def stop(self):
        self.calls.append(("stop",))

    def open_chat(self, cid):
        self.calls.append(("open", cid))

    def new_chat(self):
        self.calls.append(("new",))

    def answer_prompt(self, pid, answer):
        self.calls.append(("answer", pid, answer))

    def voice_clip(self, audio):
        self.calls.append(("voice", len(audio)))
        return self.voice_text


class FakeApi:
    def __init__(self, engine=None):
        self.e = engine


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


def post(port, path, obj, cookie, extra=None):
    body = obj if isinstance(obj, (bytes, bytearray)) else json.dumps(obj)
    r, data = req(port, "POST", path, body, {"Content-Type": "application/json", "Cookie": cookie, **(extra or {})})
    return r.status, data


class SSE:
    """Reads Server-Sent Events from a streaming GET in a background thread: items are
    (event, data, id)."""

    def __init__(self, port, path, cookie, headers=None):
        self.c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        self.c.request("GET", path, headers={"Cookie": cookie, **(headers or {})})
        self.r = self.c.getresponse()
        assert self.r.status == 200, self.r.status
        self.items = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        ev, data, eid = "message", [], None
        try:
            for raw in self.r:
                line = raw.decode().rstrip("\n")
                if not line:
                    if data:
                        self.items.append((ev, "\n".join(data), eid))
                    ev, data, eid = "message", [], None
                elif line.startswith("event: "):
                    ev = line[7:]
                elif line.startswith("data: "):
                    data.append(line[6:])
                elif line.startswith("id: "):
                    eid = line[4:]
        except Exception:
            pass

    def events(self):
        return [json.loads(d) for e, d, _ in self.items if e == "message"]

    def wait(self, pred, timeout=5):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            hits = [i for i in self.items if pred(i)]
            if hits:
                return hits
            time.sleep(0.02)
        return []

    def wait_ev(self, pred, timeout=5):
        hits = self.wait(lambda i: i[0] == "message" and pred(json.loads(i[1])), timeout)
        return [json.loads(h[1]) for h in hits]

    def close(self):
        try:
            self.r.close()
            self.c.close()
        except Exception:
            pass


def wait_for(cond, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def main():
    eng = FakeEngine()
    srv = PhoneServer(FakeApi(), eng)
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
        check("the page is the phone page: viewport-fit, manifest, home-screen meta, no bridge",
              b"viewport-fit=cover" in body and b"manifest.webmanifest" in body
              and b"apple-mobile-web-app-capable" in body and b"bridge.js" not in body and b"EventSource" in body)
        cookie = cookie_hdr.split(";")[0]
        for path in ("/manifest.webmanifest", "/icon.png"):
            r, _ = req(port, "GET", path, headers={"Cookie": cookie})
            check(f"{path} served", r.status == 200)
        for path in ("/sw.js", "/bridge.js", "/index.html", "/../engine.py"):
            r, _ = req(port, "GET", path, headers={"Cookie": cookie})
            check(f"{path} not served", r.status == 404)
        r, _ = req(port, "GET", "/manifest.webmanifest", headers={"Cookie": "va_phone=nope"})
        check("bad cookie refused", r.status == 403)
        st, _ = post(port, "/rpc", {"method": "get_state", "args": []}, cookie)
        check("no generic RPC (the phone can't reach settings or other Api methods)", st in (404, 405))

        # the event stream: a snapshot first, compact (no tool output, no hidden messages)
        events = SSE(port, "/events?cid=t1", cookie)
        snap = events.wait_ev(lambda e: e["type"] == "snapshot")
        s = snap[0] if snap else {}
        check("a new page gets a snapshot first", bool(snap) and s["chat"]["id"] == "c1" and s["chat"]["title"] == "First chat")
        check("... with the visible messages and their indexes", [m["i"] for m in s.get("messages", [])] == [0, 1, 3])
        check("... compact: no tool output", "output" not in json.dumps(s))
        check("... and the chat list", [c["id"] for c in s.get("chats", [])] == ["c1", "c2"])
        srv.broadcast({"type": "message", "chat_id": "c1", "index": 4,
                       "message": {"role": "assistant", "kind": "text", "text": "new one"}})
        got = events.wait_ev(lambda e: e["type"] == "message" and e["m"]["i"] == 4)
        check("a new message arrives as a compact event", bool(got) and got[0]["m"]["text"] == "new one")
        srv.broadcast({"type": "level", "value": 0.4})
        srv.broadcast({"type": "settings", "settings": {"phone_token": TOKEN}})
        srv.broadcast({"type": "status", "state": "thinking", "busy": True})
        srv.broadcast({"type": "status", "state": "thinking", "busy": True})
        events.wait_ev(lambda e: e["type"] == "status")
        time.sleep(0.2)
        types = [e["type"] for e in events.events()]
        check("mic levels and settings are not sent to the phone; repeated status once",
              "level" not in types and "settings" not in types and types.count("status") == 1)
        check("the token never goes down the stream", TOKEN not in json.dumps(events.events()))

        # phone -> Mac: fast POSTs, work on the worker thread
        for path, body, want in [("/send", {"text": "hello"}, ("send", "hello")), ("/stop", {}, ("stop",)),
                                 ("/chat", {"id": "c2"}, ("open", "c2")), ("/chat", {"new": True}, ("new",)),
                                 ("/answer", {"id": "p1", "answer": True}, ("answer", "p1", True))]:
            t0 = time.monotonic()
            st, _ = post(port, path, body, cookie)
            fast = time.monotonic() - t0 < 0.5
            check(f"POST {path} -> 202 at once, then done on the Mac", st == 202 and fast
                  and wait_for(lambda: want in eng.calls))
        st, _ = post(port, "/send", {"text": "  "}, cookie)
        check("an empty message is refused", st == 400)
        st, _ = post(port, "/send", {"text": "x"}, cookie, {"Origin": "https://evil.example"})
        check("cross-origin POST refused", st == 403)
        clip = (np.sin(np.arange(16000) / 7) * 8000).astype("<i2").tobytes()
        st, _ = post(port, "/voice?rid=v1", clip, cookie)
        check("a voice clip is accepted and transcribed on the Mac",
              st == 202 and wait_for(lambda: ("voice", 16000) in eng.calls))
        heard = events.wait_ev(lambda e: e["type"] == "voice")
        check("... and the phone hears what was understood", bool(heard) and heard[0]["text"] == eng.voice_text)
        st, _ = post(port, "/voice", clip[:-1], cookie)
        check("an odd-sized clip is refused", st == 400)

        # speech: only to a page with audio on; short clips by URL
        sink = RemoteSink(eng.sink_file)
        check("no phone with audio on: speech stays on the Mac", not os.path.exists(eng.sink_file))
        st, _ = post(port, "/audio", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        check("audio on -> the TTS sink points at the phone server", st == 204 and wait_for(
            lambda: os.path.exists(eng.sink_file) and open(eng.sink_file).read() == f"127.0.0.1:{srv.sink_port}"))
        pcm = (0.3 * np.sin(np.arange(24000 * 6) / 9)).astype(np.float32)
        for k in range(0, len(pcm), 6000):
            sink.send(pcm[k:k + 6000])
        sink.end()
        clips = events.wait_ev(lambda e: e["type"] == "speech_end", 10) and \
            [e for e in events.events() if e["type"] == "speech"]
        durs = [c["dur"] for c in clips or []]
        check(f"speech comes as short clips, the first short so playback starts quickly {durs}",
              len(durs) >= 2 and durs[0] <= 1.5 and abs(sum(durs) - 6.0) < 0.05)
        r, data = req(port, "GET", clips[0]["url"], headers={"Cookie": cookie}) if clips else (None, b"")
        check("a clip is fetched by URL as AAC (or WAV)", r is not None and r.status == 200
              and r.getheader("Content-Type") in ("audio/mp4", "audio/wav") and len(data) > 1000)
        r, _ = req(port, "GET", clips[0]["url"]) if clips else (None, b"")
        check("clips need the token too", r is not None and r.status == 403)
        check("no audio data in the event stream", all("url" in c and "data" not in c for c in clips or []))
        sink.stop()
        check("stop reaches the phone", bool(events.wait_ev(lambda e: e["type"] == "speech_stop")))
        st, _ = post(port, "/audio", {"on": False}, cookie, {"X-CVA-Client": "t1"})
        check("audio off -> speech back on the Mac", wait_for(lambda: not os.path.exists(eng.sink_file)))
        post(port, "/audio", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        wait_for(lambda: os.path.exists(eng.sink_file))
        events.close()
        check("the page closes -> speech back on the Mac", wait_for(lambda: not os.path.exists(eng.sink_file), 10))
        check("RemoteSink is quiet with no phone", sink.send(pcm[:100]) is False)
        sink.close()
    finally:
        srv.stop()
    check("server stopped", not srv.running())
    check("Engine.voice_clip transcribes through the normal utterance path", _voice_clip_unit())
    print("ALL PASS" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)


def _voice_clip_unit() -> bool:
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT))
    from engine import Engine
    seen = []
    fake = SimpleNamespace(models_ready=True, stt=object(), emit=seen.append,
                           _on_utterance=lambda a: (seen.append(len(a)), "hi")[1])
    loud = (np.sin(np.arange(16000) / 5) * 0.3).astype(np.float32)
    ok = Engine.voice_clip(fake, loud) == "hi" and seen == [16000]
    ok &= Engine.voice_clip(fake, np.zeros(16000, np.float32)) == ""          # silence: nothing sent
    fake.models_ready = False
    ok &= Engine.voice_clip(fake, loud) == "" and seen[-1]["type"] == "error"
    return bool(ok)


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
