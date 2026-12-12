"""4.9 offline checks: echo-cancellation mode selection, VPIO conversion, Listener fallback, the
playback sink and sink arbitration. Never opens the mic, never plays audio (all streams are fakes;
AVFoundation is only loaded for a selector check).

  .venv/bin/python tests/aec_test.py

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import ctypes
import os
import struct
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-aec-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tts"))

import aec  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)) if detail else ''}", flush=True)


def wait_for(cond, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def dominant_hz(x, sr):
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return np.fft.rfftfreq(len(x), 1 / sr)[int(np.argmax(spec))]


# ---------------------------------------------------------------- modes

def test_modes():
    real = aec.available
    try:
        rows = []
        for avail in (True, False):
            aec.available = lambda a=avail: a
            for mode, barge, want in [("auto", True, "vpio" if avail else "gate"), ("vpio", True, "vpio"),
                                      ("gate", True, "gate"), ("bogus", True, "vpio" if avail else "gate"),
                                      (None, True, "vpio" if avail else "gate"),
                                      ("auto", False, "off"), ("vpio", False, "off"), ("gate", False, "off")]:
                got = aec.resolve_mode(mode, barge)
                rows.append((avail, mode, barge, got, want))
        bad = [r for r in rows if r[3] != r[4]]
        check("resolve_mode table (auto/vpio/gate/unknown x barge-in x available)", not bad, bad or "")
    finally:
        aec.available = real
    ok = all(aec.parse_mode(v) == w for v, w in [("auto", "auto"), ("VPIO", "vpio"), ("voice processing", "vpio"),
                                                 ("echo gate", "gate"), ("gate", "gate")])
    try:
        aec.parse_mode("loud")
        ok = False
    except ValueError:
        pass
    check("parse_mode accepts auto/vpio/gate (+ synonyms), rejects others", ok)


def test_available():
    t0 = time.monotonic()
    v = aec.available()
    check("available() returns a bool (selector check only)", isinstance(v, bool), f"-> {v} in {time.monotonic() - t0:.2f}s")
    # what it inspects: a class-level selector check, nothing instantiated
    ns = aec._avf()
    cls = ns.lookUpClass("AVAudioInputNode")
    tap_meta = ns.lookUpClass("AVAudioNode").installTapOnBus_bufferSize_format_block_.__metadata__()
    err_meta = cls.setVoiceProcessingEnabled_error_.__metadata__()
    check("tap block + NSError out-pointer signatures registered",
          tap_meta["arguments"][5].get("callable") is not None and err_meta["arguments"][3]["type"].startswith(b"o"))


# ---------------------------------------------------------------- conversion

def test_conversion():
    for sr in (48000, 44100):
        t = np.arange(int(sr * 2.0)) / sr
        sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        frames = []
        vp = aec.VPIOInput(lambda d, n, tm, st: frames.append((d, n)))   # never started
        rs = aec.Resampler(sr, 16000)
        block = int(sr * 0.0213)   # ~1024 frames, odd sizes on purpose
        for i in range(0, len(sine), block):
            vp.emit(aec._to_mono16k(sine[i:i + block], sr, rs))
        n_expected = int(2.0 * 16000) // 512
        shapes = {(d.shape, d.dtype.name, n) for d, n in frames}
        out = np.concatenate([d[:, 0] for d, _ in frames])
        hz = dominant_hz(out[2000:], 16000)
        check(f"{sr} Hz sine -> 16 kHz 512-sample frames", abs(len(frames) - n_expected) <= 1 and
              shapes == {((512, 1), "float32", 512)}, f"{len(frames)} frames (want ~{n_expected}), {shapes}")
        check(f"{sr} Hz: 440 Hz tone preserved, no clicks at block edges",
              abs(hz - 440) < 5 and np.max(np.abs(np.diff(out[2000:]))) < 0.12,
              f"peak {hz:.1f} Hz, max step {np.max(np.abs(np.diff(out[2000:]))):.3f}")
    # anti-aliasing: a 12 kHz tone at 48 kHz must not fold back into the 16 kHz band
    t = np.arange(48000) / 48000
    hi = (0.5 * np.sin(2 * np.pi * 12000 * t)).astype(np.float32)
    y = aec._to_mono16k(hi, 48000)
    rms = float(np.sqrt(np.mean(y[500:] ** 2)))
    check("12 kHz at 48 kHz is filtered out (no aliasing)", rms < 0.02, f"rms {rms:.4f}")
    stereo = np.stack([np.ones(1600, np.float32), -np.ones(1600, np.float32)], axis=1)
    y = aec._to_mono16k(stereo, 16000)
    check("multi-channel input: channel 0 is used; 16 kHz passes through", len(y) == 1600 and y.min() == 1.0)

    # _on_buffer with a fake AVAudioPCMBuffer (pointer read via a patched _channel_ptr)
    frames = []
    vp = aec.VPIOInput(lambda d, n, tm, st: frames.append(d))
    vp._ns = object()
    data = (0.3 * np.sin(2 * np.pi * 300 * np.arange(48000) / 48000)).astype(np.float32)
    keep = []

    class Fmt:
        def sampleRate(self): return 48000.0
        def channelCount(self): return 1
        def isInterleaved(self): return False

    class Buf:
        def __init__(self, a): self.a = a
        def frameLength(self): return len(self.a)
        def format(self): return Fmt()

    real = aec._channel_ptr

    def fake_ptr(buf, ns):
        arr = (ctypes.POINTER(ctypes.c_float) * 1)()
        arr[0] = buf.a.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        keep.append(arr)
        return arr
    aec._channel_ptr = fake_ptr
    try:
        for i in range(0, len(data), 4800):
            vp._on_buffer(Buf(data[i:i + 4800].copy()))
    finally:
        aec._channel_ptr = real
    out = np.concatenate([f[:, 0] for f in frames]) if frames else np.zeros(1)
    check("tap path (_on_buffer): 1 s at 48 kHz -> 31 frames of 300 Hz",
          len(frames) == 31 and abs(dominant_hz(out[1000:], 16000) - 300) < 5,
          f"{len(frames)} frames, {dominant_hz(out[1000:], 16000):.1f} Hz")


# ---------------------------------------------------------------- Listener

def make_listener(mode, factory, sinks=None, barge=True):
    sys.modules.setdefault("silero_vad", types.SimpleNamespace(load_silero_vad=lambda: None))
    import voice_agent as va
    va.default_input_id = lambda: 7
    va.reinit_portaudio = lambda: None
    va.device_name = lambda i: f"dev{i}"
    return va.Listener(lambda a: None, 1.0, lambda: False, on_speech_start=lambda: None,
                       barge_in=barge, aec_mode=mode, stream_factory=factory,
                       on_aec_sink=(lambda p: sinks.append(p)) if sinks is not None else None)


class FakeStream:
    def __init__(self, kind, log, fail=False, sink_port=None):
        self.kind, self.log, self.fail, self.failed = kind, log, fail, False
        if sink_port:
            self.sink_port = sink_port

    def start(self):
        self.log.append(("start", self.kind))
        if self.fail:
            raise RuntimeError("voice processing: setVoiceProcessingEnabled failed")

    def stop(self):
        self.log.append(("stop", self.kind))

    def close(self):
        self.log.append(("close", self.kind))


def factory_for(log, fail_vpio=False):
    made = []

    def factory(kind, cb):
        s = FakeStream(kind, log, fail=(kind == "vpio" and fail_vpio), sink_port=4321 if kind == "vpio" else None)
        made.append(s)
        return s
    return factory, made


def test_listener():
    import voice_agent as va  # noqa: F401
    # vpio used
    log, sinks = [], []
    f, made = factory_for(log)
    lis = make_listener("vpio", f, sinks)
    with lis._dev_lock:
        lis._open_stream()
    check("vpio mode opens the voice-processing stream", lis.stream is made[0] and made[0].kind == "vpio"
          and lis.aec_active == "vpio", log)
    check("vpio stream's sink port is reported to the app", sinks == [4321], sinks)
    lis.set_aec_mode("off")                       # barge-in turned off
    check("barge-in off: vpio closed (sink released first), plain stream opened",
          sinks == [4321, None] and lis.stream.kind == "sd" and lis.aec_active == "off"
          and log == [("start", "vpio"), ("stop", "vpio"), ("close", "vpio"), ("start", "sd")], log)
    lis.set_aec_mode("vpio")
    check("barge-in back on: vpio reopened", lis.stream.kind == "vpio" and lis.aec_active == "vpio")
    lis.stop()
    check("mic off: stream closed, sink released", lis.stream is None and sinks[-1] is None)

    # vpio failure -> echo gate on the sounddevice stream
    log, sinks = [], []
    f, made = factory_for(log, fail_vpio=True)
    lis = make_listener("vpio", f, sinks)
    with lis._dev_lock:
        lis._open_stream()
    check("vpio failure falls back to the sounddevice stream, aec_active == gate",
          lis.stream.kind == "sd" and lis.aec_active == "gate" and ("close", "vpio") in log and not sinks, log)
    lis._close_stream()
    with lis._dev_lock:
        lis._open_stream()
    check("a failed vpio isn't retried on every reopen", [k for k in made if k.kind == "vpio"].__len__() == 1)

    # barge-in off: exactly the old behaviour
    log, sinks = [], []
    f, made = factory_for(log)
    lis = make_listener("off", f, sinks, barge=False)
    with lis._dev_lock:
        lis._open_stream()
    check("barge-in off: plain stream, never vpio", [m.kind for m in made] == ["sd"] and lis.aec_active == "off")
    lis.set_aec_mode("off")
    lis.set_aec_mode("gate")
    check("off <-> gate never reopens the mic", len(made) == 1 and lis.aec_active == "gate", log)

    # default (no hook): sounddevice path with the same arguments as before
    calls = []
    sys.modules["sounddevice"] = types.SimpleNamespace(
        InputStream=lambda **kw: (calls.append(kw), FakeStream("sd", []))[1])
    lis = make_listener("off", None, barge=False)
    with lis._dev_lock:
        lis._open_stream()
    check("default factory: sounddevice InputStream(16 kHz, mono, float32, 512)",
          calls and calls[0]["samplerate"] == 16000 and calls[0]["channels"] == 1 and
          calls[0]["dtype"] == "float32" and calls[0]["blocksize"] == 512)

    # the vpio engine reports a configuration change -> the follow thread reopens it
    log, sinks = [], []
    f, made = factory_for(log)
    lis = make_listener("vpio", f, sinks)
    lis._thread = True                      # don't start the VAD loop
    lis.start()
    made[0].failed = True
    reopened = wait_for(lambda: len(made) >= 2, 3.0)
    check("vpio engine config change -> stream reopened", reopened and lis.stream is made[-1]
          and lis.aec_active == "vpio" and sinks == [4321, None, 4321], sinks)
    lis.stop()

    import voice_agent as va
    check("gate is relaxed (not removed) while vpio is active", 1.0 < va.VPIO_BARGE_RATIO < va.BARGE_RATIO)


# ---------------------------------------------------------------- playback sink + arbitration

class FakePlayer:
    def __init__(self):
        self.queue, self.events = [], []

    def play(self, pcm):
        self.queue.append(pcm)
        self.events.append(("play", len(pcm)))

    def stop(self):
        self.queue.clear()
        self.events.append(("stop",))

    def end(self):
        self.events.append(("end",))


def test_sink():
    from remote_sink import RemoteSink
    player = FakePlayer()
    sink = aec.PlaybackSink(player)
    port = sink.start()
    f = DATA / "sink"
    f.write_text(f"127.0.0.1:{port}")
    client = RemoteSink(str(f))            # the exact client tts/server.py uses
    a = np.linspace(-1, 1, 2400, dtype=np.float32)
    client.send(a)
    client.send(a[:1200])
    ok = wait_for(lambda: len(player.queue) == 2)
    check("PCM frames over TCP are queued on the player", ok and np.allclose(player.queue[0], a)
          and len(player.queue[1]) == 1200, player.events)
    client.stop()
    ok = wait_for(lambda: ("stop",) in player.events)
    check("stop frame drops queued audio", ok and player.queue == [])
    client.send(a)
    client.end()
    ok = wait_for(lambda: player.events[-1:] == [("end",)])
    check("end-of-utterance frame handled", ok and player.events[-2:] == [("play", 2400), ("end",)], player.events)
    # a raw client with a frame split across writes
    import socket
    s = socket.create_connection(("127.0.0.1", port))
    body = np.ones(100, "<f4").tobytes()
    msg = struct.pack("<I", len(body)) + body
    s.sendall(msg[:3])
    time.sleep(0.05)
    s.sendall(msg[3:])
    ok = wait_for(lambda: player.events[-1] == ("play", 100))
    check("frames split across TCP writes are reassembled", ok)
    s.close()
    client.close()
    sink.close()
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        closed = False
    except OSError:
        closed = True
    check("close() stops listening", closed and sink.port is None)


def test_arbitration():
    rows = [((None, None), None), ((5000, None), "127.0.0.1:5000"), ((None, 6000), "127.0.0.1:6000"),
            ((5000, 6000), "127.0.0.1:5000")]
    bad = [(a, aec.sink_target(*a), w) for a, w in rows if aec.sink_target(*a) != w]
    check("sink_target: phone wins, then AEC, else none", not bad, bad or "")

    path = str(DATA / "sinkfile")
    aec.write_sink_file(path, "127.0.0.1:1")
    ok = Path(path).read_text() == "127.0.0.1:1"
    aec.write_sink_file(path, None)
    aec.write_sink_file(path, None)     # removing twice is fine
    check("write_sink_file writes and removes", ok and not os.path.exists(path))

    from web_server import PhoneServer
    eng = SimpleNamespace(sink_file=path, settings={}, aec_sink_port=None)
    ps = PhoneServer(None, eng)
    ps.sink_port = 5000
    ps._update_sink_file()
    a = os.path.exists(path)
    eng.aec_sink_port = 6000
    ps._update_sink_file()
    b = Path(path).read_text()
    ps._audio_pages = lambda: True      # a phone with audio on is connected
    ps._update_sink_file()
    c = Path(path).read_text()
    ps._audio_pages = lambda: False     # the phone left: back to the AEC sink
    ps._update_sink_file()
    d = Path(path).read_text()
    eng.aec_sink_port = None
    ps._update_sink_file()
    e = os.path.exists(path)
    check("PhoneServer._update_sink_file arbitration (none/aec/phone/aec/none)",
          (a, b, c, d, e) == (False, "127.0.0.1:6000", "127.0.0.1:5000", "127.0.0.1:6000", False), (a, b, c, d, e))
    old = SimpleNamespace(sink_file=path, settings={})   # an engine without the attribute
    ps2 = PhoneServer(None, old)
    ps2.sink_port, ps2._audio_pages = 5000, (lambda: True)
    ps2._update_sink_file()
    ok = Path(path).read_text() == "127.0.0.1:5000"
    ps2._audio_pages = lambda: False
    ps2._update_sink_file()
    check("PhoneServer still works with an engine lacking aec_sink_port", ok and not os.path.exists(path))

    from engine import Engine
    fake = SimpleNamespace(phone=None, sink_file=path, aec_sink_port=None)
    Engine._on_aec_sink(fake, 7000)
    a = Path(path).read_text()
    Engine._on_aec_sink(fake, None)
    check("Engine._on_aec_sink writes/removes the sink file (no phone server)",
          a == "127.0.0.1:7000" and not os.path.exists(path) and fake.aec_sink_port is None)
    fake.phone = PhoneServer(None, fake)
    fake.phone.sink_port, fake.phone._audio_pages = 5000, (lambda: True)
    Engine._on_aec_sink(fake, 7000)
    check("Engine._on_aec_sink defers to the phone while one listens", Path(path).read_text() == "127.0.0.1:5000")
    fake.phone._audio_pages = lambda: False
    Engine._on_aec_sink(fake, None)


# ---------------------------------------------------------------- settings

def test_settings():
    import engine as engmod
    check("aec_mode defaults to auto", engmod.DEFAULT_SETTINGS.get("aec_mode") == "auto")

    sys.path.insert(0, str(ROOT / "tests"))
    import app_tools
    captured = {}
    real = app_tools.create_sdk_mcp_server
    app_tools.create_sdk_mcp_server = lambda name, tools: captured.setdefault("tools", tools)

    class E:
        def __init__(self):
            self.settings = {"aec_mode": "auto", "barge_in": True, "mute": False, "allow": [], "cwd": "/tmp"}
            self.phone, self.chat, self.events = None, {"id": "c", "messages": [], "cwd": "/tmp"}, []

        def update_settings(self, ch):
            self.settings.update(ch)
            return self.settings

        def emit(self, ev):
            self.events.append(ev)

        async def _open_prompt(self, d):
            return True

        def extra_app_tools(self):
            return []
    e = E()
    try:
        app_tools.build_app_server(e)
    finally:
        app_tools.create_sdk_mcp_server = real
    tools = {t.name: t.handler for t in captured["tools"]}
    asyncio.run(tools["change_setting"]({"name": "aec_mode", "value": "gate"}))
    a = e.settings["aec_mode"]
    asyncio.run(tools["change_setting"]({"name": "echo cancellation", "value": "voice processing"}))
    b = e.settings["aec_mode"]
    r = asyncio.run(tools["change_setting"]({"name": "aec_mode", "value": "banana"}))
    check("change_setting accepts aec_mode (gate, 'voice processing'), rejects junk",
          (a, b, e.settings["aec_mode"]) == ("gate", "vpio", "vpio") and r.get("is_error"), (a, b, r))

    # Engine.update_settings re-targets the listener's mode
    class L:
        def __init__(self):
            self.modes, self.barge_in, self.needed_silence = [], False, None

        def set_aec_mode(self, m):
            self.modes.append(m)
    eng = engmod.Engine.__new__(engmod.Engine)
    eng.settings = dict(engmod.DEFAULT_SETTINGS)
    eng.listener, eng.phone, eng.busy, eng.chat = L(), None, True, {"cwd": eng.settings["cwd"]}
    eng._write_json = lambda *a: None
    real_av = aec.available
    aec.available = lambda: True
    try:
        eng.update_settings({"barge_in": True})
        eng.update_settings({"aec_mode": "gate"})
        eng.update_settings({"barge_in": False})
        eng.update_settings({"silence": 1.2})
    finally:
        aec.available = real_av
    check("update_settings: barge_in / aec_mode changes re-target the listener (vpio, gate, off)",
          eng.listener.modes == ["vpio", "gate", "off"] and eng.listener.barge_in is False, eng.listener.modes)


def main():
    tests = [test_modes, test_available, test_conversion, test_listener, test_sink, test_arbitration, test_settings]
    if os.environ.get("CVA_CI"):      # ci: skip test_listener (the Listener loads the Silero VAD / torch)
        tests.remove(test_listener)
        print("SKIP  test_listener (CI: no models)")
    for t in tests:
        try:
            t()
        except Exception as e:
            traceback.print_exc()
            check(f"{t.__name__} raised", False, e)
    failed = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
