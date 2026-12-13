"""Phone web server (app/web_server.py), tested without a phone, a mic or speakers.

  .venv/bin/python tests/phone_test.py

Starts PhoneServer on a random 127.0.0.1 port with a fake Engine/Api and checks the token gate, the
cookie, the localhost binding, the page (the Mac window's UI + phone_bridge.js), /rpc (every Api method
but native dialogs; retries run once), the event stream (the engine's own events, big ones by URL),
hands-free voice chat (/mic, /audio/in, the Mac mic pausing and resuming), and the TTS sink -> short
speech clips fetched by URL. Helpers here are reused by phone_link_test.py.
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
import web_server  # noqa: E402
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
            {"role": "assistant", "kind": "speech", "text": "Hello there"}]}
        self.prompts = {}
        self.models_ready = True
        self.listening = True          # the Mac mic
        self.phone_mic = False
        self._state = "idle"
        self.calls = []
        self.audio = []

    def _shown_busy(self):
        return False

    def list_chats(self):
        return [{"id": "c1", "title": "First chat", "updated": 1, "cwd": "/tmp"},
                {"id": "c2", "title": "Second", "updated": 0, "cwd": "/tmp", "busy": True, "unread": 2}]

    def update_settings(self, changes):
        self.settings.update(changes)
        return self.settings

    def set_phone_mic(self, on, why="", resume=True):
        self.calls.append(("phone_mic", bool(on), why))
        if not self.models_ready:
            return False
        self.phone_mic = bool(on)
        self.listening = not on
        return self.phone_mic

    def phone_audio(self, audio):
        if not self.phone_mic:
            return False
        self.audio.append(audio)
        return True


class FakeApi:
    """The Api methods the phone calls (app/main.py), recorded."""

    def __init__(self, engine=None):
        self.e = engine
        self.calls = []
        self.slow = threading.Event()

    def get_state(self):
        return {"settings": self.e.settings, "chat": self.e.chat, "chats": self.e.list_chats(), "listening": True}

    def send_text(self, text, images=None):
        self.calls.append(("send", text, len(images or [])))

    def update_settings(self, changes):
        self.calls.append(("settings", changes))
        return self.e.update_settings(changes)

    def stop(self):
        self.calls.append(("stop",))

    def boom(self):
        raise RuntimeError("it broke")

    def wait_a_bit(self):
        self.calls.append(("wait",))
        time.sleep(0.6)
        return "waited"

    def choose_folder(self):
        self.calls.append(("dialog",))
        return "/"

    def _private(self):
        return "secret"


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


def rpc(port, cookie, method, *args, rid=None, extra=None):
    st, data = post(port, "/rpc", {"method": method, "args": list(args), **({"rid": rid} if rid else {})}, cookie, extra)
    try:
        return st, json.loads(data)
    except ValueError:
        return st, {}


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
        check("the page is the Mac window's UI (index.html) with the bridge loaded first, phone class, home-screen meta",
              b"viewport-fit=cover" in body and b"manifest.webmanifest" in body and b'class="phone"' in body
              and b"apple-mobile-web-app-capable" in body and b'id="settings"' in body
              and body.index(b"phone_bridge.js") < body.index(b'src="follow.js"'))
        cookie = cookie_hdr.split(";")[0]
        for path in ("/manifest.webmanifest", "/icon.png", "/phone_bridge.js", "/agents.js", "/library.js",
                     "/models.js", "/wizard.js", "/update.js", "/follow.js", "/sw.js"):
            r, _ = req(port, "GET", path, headers={"Cookie": cookie})
            check(f"{path} served", r.status == 200)
        for path in ("/phone.html", "/index.html", "/../engine.py", "/web_server.py", "/bridge.js"):
            r, _ = req(port, "GET", path, headers={"Cookie": cookie})
            check(f"{path} not served", r.status == 404)
        r, _ = req(port, "GET", "/agents.js")
        check("scripts need the token too", r.status == 403)
        r, _ = req(port, "GET", "/manifest.webmanifest", headers={"Cookie": "va_phone=nope"})
        check("bad cookie refused", r.status == 403)

        # phone -> Mac: /rpc calls the Api (everything but native dialogs and private names)
        st, j = rpc(port, cookie, "get_state")
        check("rpc get_state -> the Mac window's state", st == 200 and j["result"]["chat"]["id"] == "c1")
        st, j = rpc(port, cookie, "update_settings", {"full_access": True, "phone_network": "lan"})
        check("rpc update_settings: every setting, even full access and the phone's own (user's decision)",
              st == 200 and eng.settings["full_access"] is True and eng.settings["phone_network"] == "lan")
        eng.settings["phone_network"] = "local"
        st, j = rpc(port, cookie, "send_text", "hello", [{"data": "aGk=", "media_type": "image/png"}])
        check("rpc send_text with an image", st == 200 and ("send", "hello", 1) in api.calls)
        st, j = rpc(port, cookie, "choose_folder")
        check("a native Mac dialog can't be opened from the phone (403)", st == 403 and ("dialog",) not in api.calls)
        st, j = rpc(port, cookie, "_private")
        check("private names refused", st == 403)
        st, j = rpc(port, cookie, "no_such_method")
        check("unknown methods refused", st == 403)
        st, j = rpc(port, cookie, "boom")
        check("an Api error comes back as 500 with the message", st == 500 and "it broke" in j.get("error", ""))
        st, _ = post(port, "/rpc", b"{not json", cookie)
        check("bad JSON -> 400", st == 400)
        st, _ = post(port, "/rpc", {"method": "stop", "args": []}, cookie, {"Origin": "https://evil.example"})
        check("cross-origin POST refused", st == 403 and ("stop",) not in api.calls)
        res = []
        th = threading.Thread(target=lambda: res.append(rpc(port, cookie, "wait_a_bit", rid="r-1")))
        th.start()
        time.sleep(0.2)
        res.append(rpc(port, cookie, "wait_a_bit", rid="r-1"))     # the phone retried before the answer came
        th.join(5)
        check("a retried call (same request id) runs once and both get the answer",
              api.calls.count(("wait",)) == 1 and [r[1].get("result") for r in res] == ["waited", "waited"])
        r, data = req(port, "POST", "/rpc", json.dumps({"method": "get_state", "args": []}),
                      {"Content-Type": "application/json", "Cookie": cookie, "Accept-Encoding": "gzip"})
        check("rpc answers are gzipped", r.getheader("Content-Encoding") == "gzip")

        # the event stream: the engine's own events with ids; big ones by URL; no mic levels
        events = SSE(port, "/events?cid=t1", cookie)
        hello = events.wait(lambda i: i[0] == "hello")
        check("a new page gets 'hello' with the stream's start id", bool(hello) and hello[0][2])
        srv.broadcast({"type": "message", "chat_id": "c1", "index": 3,
                       "message": {"role": "assistant", "kind": "text", "text": "new one"}})
        got = events.wait_ev(lambda e: e["type"] == "message")
        check("an engine event arrives as the Mac window gets it", bool(got) and got[0]["message"]["text"] == "new one"
              and got[0]["index"] == 3)
        srv.broadcast({"type": "level", "value": 0.4})
        srv.broadcast({"type": "settings", "settings": {"mute": True}})
        events.wait_ev(lambda e: e["type"] == "settings")
        time.sleep(0.2)
        types = [e["type"] for e in events.events()]
        check("settings events reach the phone; mic levels don't", "settings" in types and "level" not in types)
        bigchat = {"type": "chat", "chat": {"id": "c9", "messages": [{"role": "assistant", "text": "x" * 200_000}]}}
        srv.broadcast(bigchat)
        big = events.wait_ev(lambda e: e["type"] == "_big")
        check("a big event (200 KB chat) goes by URL", bool(big) and big[0]["of"] == "chat" and big[0]["url"].startswith("/big/"))
        r, data = req(port, "GET", big[0]["url"], headers={"Cookie": cookie, "Accept-Encoding": "gzip"}) if big else (None, b"")
        check("... fetched gzipped", r is not None and r.status == 200 and r.getheader("Content-Encoding") == "gzip"
              and len(data) < 20_000)
        r, _ = req(port, "GET", "/big/nope", headers={"Cookie": cookie})
        check("an unknown big event -> 404 (the page reloads its state)", r.status == 404)
        srv.broadcast({"type": "weird", "obj": object()})
        check("an event that isn't JSON is sent with default=str (no crash)",
              bool(events.wait_ev(lambda e: e["type"] == "weird")))

        # hands-free voice chat: /mic, /audio/in, the Mac mic pauses, a vanished phone gives it back
        st, data = post(port, "/mic", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        check("POST /mic on -> voice chat on, Mac mic paused", st == 200 and json.loads(data)["on"] is True
              and eng.phone_mic and not eng.listening and srv._mic_owner == "t1")
        pcm = (np.sin(np.arange(3200) / 5) * 8000).astype("<i2").tobytes()
        st, _ = post(port, "/audio/in?fmt=i16", pcm, cookie, {"X-CVA-Client": "t1"})
        check("a 200 ms int16 chunk reaches the Mac's speech path", st == 204 and len(eng.audio) == 1
              and len(eng.audio[0]) == 3200 and abs(float(np.max(eng.audio[0])) - 8000 / 32768) < 1e-3)
        st, _ = post(port, "/audio/in?fmt=ulaw", bytes([200]) * 1600, cookie, {"X-CVA-Client": "t1"})
        check("mu-law chunks too", st == 204 and len(eng.audio) == 2 and len(eng.audio[1]) == 1600)
        st, _ = post(port, "/audio/in", b"", cookie, {"X-CVA-Client": "t1"})
        check("an empty chunk is a keep-alive", st == 204 and len(eng.audio) == 2)
        st, _ = post(port, "/audio/in", pcm, cookie, {"X-CVA-Client": "someone-else"})
        check("audio from a page that isn't in voice chat -> 409", st == 409 and len(eng.audio) == 2)
        st, _ = post(port, "/audio/in", b"\0" * (70 * 1024), cookie, {"X-CVA-Client": "t1"})
        check("an oversized chunk -> 413", st == 413)
        st, data = post(port, "/mic", {"on": False}, cookie, {"X-CVA-Client": "t1"})
        check("POST /mic off -> voice chat off, Mac mic back", json.loads(data)["on"] is False and not eng.phone_mic
              and eng.listening and srv._mic_owner is None)
        old_idle = web_server.MIC_IDLE_S
        web_server.MIC_IDLE_S = 1.5
        post(port, "/mic", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        t0 = time.monotonic()
        check("a phone that stops sending audio loses voice chat (Mac mic resumes)",
              wait_for(lambda: not eng.phone_mic, 6) and eng.listening and srv._mic_owner is None
              and any(c[0] == "phone_mic" and not c[1] and "no audio" in c[2] for c in eng.calls))
        check(f"... after about MIC_IDLE_S ({time.monotonic() - t0:.1f} s)", 1.0 < time.monotonic() - t0 < 4.5)
        web_server.MIC_IDLE_S = old_idle
        eng.models_ready = False
        st, data = post(port, "/mic", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        check("no speech recognition loaded -> /mic says off", json.loads(data)["on"] is False and not eng.phone_mic)
        eng.models_ready = True
        post(port, "/mic", {"on": True}, cookie, {"X-CVA-Client": "t1"})
        srv.stop()
        check("the server stopping ends voice chat", not eng.phone_mic and eng.listening)
        assert srv.start(port=0)
        port = srv.port
        events.close()
        events = SSE(port, "/events?cid=t1", cookie)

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
    check("Engine.set_phone_mic pauses the Mac mic and resumes it", _phone_mic_unit())
    print("ALL PASS" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)


def _phone_mic_unit() -> bool:
    """The real Engine.set_phone_mic / set_listening / phone_audio on a stand-in engine."""
    import threading as th
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT))
    from engine import Engine
    log = []

    class L:
        stream, _thread, frames, level = None, None, None, 0.0

        def start(self):
            log.append("open")
            self.stream = object()

        def stop(self):
            if self.stream is not None:
                log.append("close")
            self.stream = None
    ev = []
    e = SimpleNamespace(models_ready=True, listener=L(), listening=False, phone_mic=False, _mac_mic_resume=False,
                        _phone_mic_lock=th.RLock(), emit=ev.append, _push_state=lambda force=False: None,
                        typing=lambda: False, fed=[])
    e.set_listening = lambda on, take_over=False: Engine.set_listening(e, on, take_over)
    e.set_phone_mic = lambda on, why="", resume=True: Engine.set_phone_mic(e, on, why, resume)
    e.feed_remote_audio = lambda a: e.fed.append(len(a))
    e.set_listening(True)
    ok = log == ["open"] and e.listening
    ok &= e.set_phone_mic(True, why="test") is True and log == ["open", "close"] and not e.listening and e.phone_mic
    ok &= Engine.phone_audio(e, np.zeros(320, np.float32)) is True and e.fed == [320]
    ok &= e.set_listening(True) is False and log == ["open", "close"]        # Mac mic stays paused (remembered)
    ok &= e.set_phone_mic(False, why="done") is False and log == ["open", "close", "open"] and e.listening
    ok &= Engine.phone_audio(e, np.zeros(320, np.float32)) is False
    e.set_phone_mic(True)
    ok &= e.set_listening(True, take_over=True) is True and not e.phone_mic and e.listening   # Mac's button takes over
    ok &= any(x.get("type") == "phone_mic" and x["on"] is False for x in ev)
    e.set_listening(False)
    e.set_phone_mic(True)
    e.set_phone_mic(False)
    ok &= not e.listening                                                    # the Mac mic was off: stays off
    return bool(ok)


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
