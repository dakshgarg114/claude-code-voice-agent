"""4.9: barge-in that works on speakers, using Apple's voice-processing echo cancellation (VPIO).

While barge-in is on, the mic can be captured through an AVAudioEngine whose input node has voice
processing enabled. VPIO removes from the mic signal whatever the SAME engine plays, so Claude's
speech is routed through that engine too: tts/server.py already sends its audio to a local TCP "sink"
while the file named by KOKORO_SINK_FILE exists (tts/remote_sink.py), and PlaybackSink below is such
a sink that plays the audio on an AVAudioPlayerNode of the voice-processing engine.

  resolve_mode(aec_mode, barge_in) -> "off" | "vpio" | "gate"   (settings["aec_mode"]: auto/vpio/gate)
  VPIOInput(callback)          drop-in for the sounddevice InputStream the Listener uses
  PlaybackSink(player)         127.0.0.1 TCP sink (remote_sink framing) feeding a player
  sink_target(phone, aec)      which sink the TTS uses: a listening phone wins, then the AEC sink

The echo-level gate in voice_agent.Listener stays as the fallback ("gate"). Nothing here runs when
barge-in is off. AVFoundation is reached through PyObjC (the AVFoundation wrapper isn't installed,
so the system framework is loaded with objc.loadBundle and the few block / out-pointer signatures
are registered by hand). Audio buffers are read and written through raw pointers via ctypes.
"""

import ctypes
import os
import socket
import struct
import sys
import threading

import numpy as np

MODES = ("auto", "vpio", "gate")
STOP_LEN, END_LEN = 0, 0xFFFFFFFF
MAX_FRAME = 8 * 1024 * 1024
TTS_SR = 24000                 # kokoro-tts sends float32 mono 24 kHz
DUCKING_LEVEL_MIN = 10         # AVAudioVoiceProcessingOtherAudioDuckingLevelMin
AVF_PATH = "/System/Library/Frameworks/AVFoundation.framework"


def log(msg: str):
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- mode selection


def parse_mode(value) -> str:
    """Strict converter for change_setting: auto / vpio / gate (a few spoken synonyms)."""
    s = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    s = {"automatic": "auto", "default": "auto", "voice_processing": "vpio", "echo_cancellation": "vpio",
         "aec": "vpio", "on": "vpio", "echo_gate": "gate", "level_gate": "gate"}.get(s, s)
    if s not in MODES:
        raise ValueError(f"aec_mode must be one of {', '.join(MODES)}")
    return s


def resolve_mode(aec_mode: str, barge_in: bool) -> str:
    """The mode the Listener should use. Barge-in off -> "off" (nothing changes). Unknown -> auto."""
    if not barge_in:
        return "off"
    mode = aec_mode if aec_mode in MODES else "auto"
    if mode == "auto":
        return "vpio" if available() else "gate"
    return mode


def device_summary() -> str:
    """6.3: the default input and output (names), for the log when voice processing can't start.
    Apple's voice processing fails (-10875) when the two don't pair up, e.g. AirPods mic + Mac speakers."""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tts"))
        from coreaudio import default_input_id, default_output_id, device_name
        return f"input {device_name(default_input_id()) or '?'}, output {device_name(default_output_id()) or '?'}"
    except Exception as e:
        return f"devices unknown ({e})"


# ---------------------------------------------------------------- AVFoundation via PyObjC

_AVF = None
_AVF_LOCK = threading.Lock()


def _avf():
    """Load AVFoundation once and register the signatures PyObjC can't know without the wrapper.
    Returns a namespace with lookUpClass(name) and the config-change notification name."""
    global _AVF
    with _AVF_LOCK:
        if _AVF is not None:
            return _AVF
        import objc

        try:
            import AVFoundation  # noqa: F401  (if pyobjc-framework-AVFoundation is ever installed)
        except ImportError:
            objc.loadBundle("AVFoundation", {}, bundle_path=AVF_PATH, scan_classes=False)
        reg = objc.registerMetaDataForSelector
        block = lambda *args: {"callable": {"retval": {"type": b"v"},  # noqa: E731
                                            "arguments": {i: {"type": t} for i, t in enumerate((b"^v",) + args)}}}
        reg(b"AVAudioNode", b"installTapOnBus:bufferSize:format:block:", {"arguments": {5: block(b"@", b"@")}})
        reg(b"AVAudioPlayerNode", b"scheduleBuffer:completionHandler:", {"arguments": {3: block()}})
        for cls in (b"AVAudioIONode", b"AVAudioInputNode"):
            reg(cls, b"setVoiceProcessingEnabled:error:", {"arguments": {3: {"type_modifier": b"o"}}})
        reg(b"AVAudioEngine", b"startAndReturnError:", {"arguments": {2: {"type_modifier": b"o"}}})
        names = {}
        try:
            bundle = objc.loadBundle("AVFoundation", {}, bundle_path=AVF_PATH, scan_classes=False)
            objc.loadBundleVariables(bundle, names, [("AVAudioEngineConfigurationChangeNotification", b"@")])
        except Exception:
            pass

        class NS:
            lookUpClass = staticmethod(objc.lookUpClass)
            pyobjc_id = staticmethod(objc.pyobjc_id)
            config_change = names.get("AVAudioEngineConfigurationChangeNotification",
                                      "AVAudioEngineConfigurationChangeNotification")
        _AVF = NS
        return _AVF


def available() -> bool:
    """AVFoundation loads and the input node supports voice processing (selector check only:
    nothing is instantiated, no audio device is touched)."""
    try:
        cls = _avf().lookUpClass("AVAudioInputNode")
        return bool(cls.instancesRespondToSelector_(b"setVoiceProcessingEnabled:error:"))
    except Exception:
        return False


_LIBOBJC = None


def _channel_ptr(objc_buffer, ns):
    """float * const * of an AVAudioPCMBuffer, via objc_msgSend (PyObjC can't return ^^f usefully)."""
    global _LIBOBJC
    if _LIBOBJC is None:
        lib = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        lib.sel_registerName.restype = ctypes.c_void_p
        lib.sel_registerName.argtypes = [ctypes.c_char_p]
        send = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", lib))
        _LIBOBJC = (send, lib.sel_registerName(b"floatChannelData"))
    send, sel = _LIBOBJC
    p = send(ns.pyobjc_id(objc_buffer), sel)
    if not p:
        raise RuntimeError("buffer has no float channel data")
    return ctypes.cast(p, ctypes.POINTER(ctypes.POINTER(ctypes.c_float)))


# ---------------------------------------------------------------- conversion (pure, testable)


class Resampler:
    """Streaming mono resampler: windowed-sinc low-pass (when downsampling) + linear interpolation,
    with state carried across blocks so there are no clicks at block edges. numpy only."""

    def __init__(self, sr_in: float, sr_out: float = 16000, taps: int = 63):
        self.sr_in, self.sr_out = float(sr_in), float(sr_out)
        self.step = self.sr_in / self.sr_out
        self.h = None
        if self.sr_in > self.sr_out:
            fc = 0.45 * self.sr_out / self.sr_in            # cycles per input sample (~7.2 kHz)
            n = np.arange(taps) - (taps - 1) / 2
            h = 2 * fc * np.sinc(2 * fc * n) * np.blackman(taps)
            self.h = (h / h.sum()).astype(np.float32)
            self.hist = np.zeros(taps - 1, dtype=np.float32)
        self.buf = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def process(self, x) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        if self.sr_in == self.sr_out:
            return x.copy()
        if self.h is not None:
            full = np.concatenate([self.hist, x])
            x = np.convolve(full, self.h, mode="valid").astype(np.float32)
            self.hist = full[len(full) - len(self.hist):]
        buf = np.concatenate([self.buf, x])
        last = len(buf) - 1
        if last <= self.pos:
            self.buf = buf
            return np.zeros(0, dtype=np.float32)
        n = int(np.ceil((last - self.pos) / self.step))
        t = self.pos + self.step * np.arange(n)
        out = np.interp(t, np.arange(len(buf)), buf).astype(np.float32)
        pos = self.pos + self.step * n
        drop = int(pos)
        self.buf, self.pos = buf[drop:], pos - drop
        return out


def _to_mono16k(samples, sr: float, resampler: Resampler | None = None) -> np.ndarray:
    """Channel 0 of (frames,) or (frames, channels) audio at sr -> float32 mono 16 kHz.
    Pass a Resampler to keep state across successive blocks of one stream."""
    a = np.asarray(samples, dtype=np.float32)
    if a.ndim > 1:
        a = a[:, 0]
    return (resampler or Resampler(sr, 16000)).process(a)


class FrameChunker:
    """Buffers samples and emits fixed (blocksize, 1) float32 frames, like a sounddevice stream."""

    def __init__(self, blocksize: int = 512):
        self.blocksize = blocksize
        self.pending = np.zeros(0, dtype=np.float32)

    def push(self, x) -> list:
        self.pending = np.concatenate([self.pending, np.asarray(x, dtype=np.float32).reshape(-1)])
        out = []
        while len(self.pending) >= self.blocksize:
            f, self.pending = self.pending[:self.blocksize], self.pending[self.blocksize:]
            out.append(f.reshape(self.blocksize, 1).copy())
        return out


# ---------------------------------------------------------------- sink arbitration


def sink_target(phone_port, aec_port) -> str | None:
    """Where the TTS server should send speech: a listening phone wins, then the echo-cancelling
    engine's sink, else nowhere (None: remove the file, speech plays on the Mac speakers)."""
    if phone_port:
        return f"127.0.0.1:{int(phone_port)}"
    if aec_port:
        return f"127.0.0.1:{int(aec_port)}"
    return None


def write_sink_file(path: str | None, target: str | None):
    """Atomically write "host:port" into path, or remove it when target is None. Never raises."""
    if not path:
        return
    try:
        if target:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                f.write(target)
            os.replace(tmp, path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError as e:
        log(f"sink file: {e}")


# ---------------------------------------------------------------- playback sink (TCP -> player)


def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class PlaybackSink:
    """127.0.0.1 TCP listener speaking tts/remote_sink.py's framing. Received PCM goes to
    player.play(float32 mono 24 kHz array); a stop frame calls player.stop() (drop queued audio);
    an end frame calls player.end(). The player is injected, so this is testable without audio."""

    def __init__(self, player):
        self.player = player
        self.port = None
        self._sock = None
        self._conns: list = []
        self._lock = threading.Lock()

    def start(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(4)
        self._sock, self.port = s, s.getsockname()[1]
        threading.Thread(target=self._accept, args=(s,), daemon=True, name="aec-sink").start()
        return self.port

    def _accept(self, s):
        while True:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            with self._lock:
                if self._sock is None:
                    conn.close()
                    return
                self._conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            with conn:
                while True:
                    head = _recv_exact(conn, 4)
                    if head is None:
                        return
                    (n,) = struct.unpack("<I", head)
                    if n == STOP_LEN:
                        self._call("stop")
                        continue
                    if n == END_LEN:
                        self._call("end")
                        continue
                    if n > MAX_FRAME:
                        return
                    body = _recv_exact(conn, n)
                    if body is None:
                        return
                    a = np.frombuffer(body[: len(body) // 4 * 4], dtype="<f4").astype(np.float32)
                    if len(a):
                        self._call("play", a)
        except OSError:
            return
        finally:
            with self._lock:
                if conn in self._conns:
                    self._conns.remove(conn)

    def _call(self, name, *args):
        fn = getattr(self.player, name, None)
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as e:
            log(f"aec sink: player.{name} failed: {e}")

    def close(self):
        with self._lock:
            s, self._sock = self._sock, None
            conns, self._conns = self._conns, []
        for c in ([s] if s else []) + conns:
            try:
                c.close()
            except OSError:
                pass
        self.port = None


# ---------------------------------------------------------------- the voice-processing engine


class _EnginePlayer:
    """AVAudioPlayerNode on the voice-processing engine (so VPIO has the playback as reference)."""

    def __init__(self, node, fmt, ns):
        self.node, self.fmt, self.ns = node, fmt, ns
        self.buffer_cls = ns.lookUpClass("AVAudioPCMBuffer")

    def play(self, pcm: np.ndarray):
        a = np.ascontiguousarray(pcm, dtype=np.float32)
        n = len(a)
        if not n:
            return
        buf = self.buffer_cls.alloc().initWithPCMFormat_frameCapacity_(self.fmt, n)
        if buf is None:
            raise RuntimeError("could not allocate a playback buffer")
        ctypes.memmove(_channel_ptr(buf, self.ns)[0], a.ctypes.data, n * 4)
        buf.setFrameLength_(n)
        self.node.scheduleBuffer_completionHandler_(buf, None)
        if not self.node.isPlaying():
            self.node.play()

    def stop(self):
        self.node.stop()      # drops every scheduled buffer
        self.node.play()

    def end(self):
        pass


FIRST_AUDIO_TIMEOUT = 2.0      # seconds the voice-processing tap may take to deliver its first buffer


class VPIOInput:
    """Mic capture through AVAudioEngine with voice processing (echo cancellation) on. Same surface
    as sounddevice.InputStream for the Listener: start(), stop(), close(), and
    callback(data, frames, time, status) with data float32 (blocksize, 1) at `samplerate` mono.

    start() also starts a PlaybackSink (self.sink_port) whose audio plays through this engine.
    Every AVFoundation failure raises RuntimeError so the caller can fall back to the echo gate.
    self.failed turns True if the audio configuration changes under the engine (device switch);
    the Listener then reopens it."""

    def __init__(self, callback, samplerate: int = 16000, blocksize: int = 512):
        self.callback = callback
        self.samplerate = samplerate
        self.chunker = FrameChunker(blocksize)
        self.resampler = None
        self._resampler_sr = None
        self.engine = None
        self.input = None
        self.player = None
        self.sink = None
        self.sink_port = None
        self.failed = False
        self.running = False
        self.buffers = 0             # tap callbacks so far (the first-audio safety net)
        self._observer = None
        self._tap = None
        self._ns = None

    def _step(self, what, fn, *args):
        try:
            r = fn(*args)
        except Exception as e:
            raise RuntimeError(f"voice processing: {what} failed: {e}") from e
        if isinstance(r, tuple) and len(r) == 2 and isinstance(r[0], bool):   # (ok, NSError)
            ok, err = r
            if not ok:
                raise RuntimeError(f"voice processing: {what} failed: {err}")
        elif r is False:
            raise RuntimeError(f"voice processing: {what} failed")
        return r

    def start(self):
        if self.running:
            return
        try:
            self._start()
        except Exception:
            self.close()
            raise

    def _start(self):
        ns = self._ns = _avf()
        engine_cls = ns.lookUpClass("AVAudioEngine")
        self.engine = engine = self._step("AVAudioEngine()", lambda: engine_cls.alloc().init())
        self.input = inp = self._step("inputNode", engine.inputNode)
        if inp is None:
            raise RuntimeError("voice processing: no input device")
        self._step("setVoiceProcessingEnabled", inp.setVoiceProcessingEnabled_error_, True, None)
        if inp.respondsToSelector_(b"setVoiceProcessingOtherAudioDuckingConfiguration:"):
            try:   # macOS 14+: don't duck other audio (e.g. the app's own replay voice) more than needed
                inp.setVoiceProcessingOtherAudioDuckingConfiguration_((False, DUCKING_LEVEL_MIN))
            except Exception as e:
                log(f"voice processing: ducking config not set ({e})")
        fmt_in = self._step("input format", inp.outputFormatForBus_, 0)
        sr = float(fmt_in.sampleRate()) if fmt_in is not None else 0.0
        if sr <= 0:
            raise RuntimeError("voice processing: input has no usable format")

        # playback path: AVAudioPlayerNode (float32 mono 24 kHz) -> main mixer -> output
        fmt_cls = ns.lookUpClass("AVAudioFormat")
        play_fmt = self._step("playback format",
                              lambda: fmt_cls.alloc().initStandardFormatWithSampleRate_channels_(float(TTS_SR), 1))
        node = self._step("AVAudioPlayerNode()", lambda: ns.lookUpClass("AVAudioPlayerNode").alloc().init())
        self._step("attach player", engine.attachNode_, node)
        mixer = self._step("mainMixerNode", engine.mainMixerNode)
        self._step("connect player", engine.connect_to_format_, node, mixer, play_fmt)
        self.player = _EnginePlayer(node, play_fmt, ns)

        def tap(buffer, when):
            try:
                self._on_buffer(buffer)
            except Exception as e:   # never raise into AVFoundation's thread
                if not getattr(self, "_tap_err", False):
                    self._tap_err = True
                    log(f"voice processing: tap error: {e}")
        self._tap = tap
        # 6.3: with voice processing on, the input node can report 5+ channels; ask for a mono tap at
        # the node's rate and let the engine convert (falls back to the node's own format)
        mono = None
        try:
            mono = fmt_cls.alloc().initStandardFormatWithSampleRate_channels_(sr, 1)
            inp.installTapOnBus_bufferSize_format_block_(0, 1024, mono, tap)
        except Exception as e:
            if mono is not None:
                log(f"voice processing: mono tap refused ({e}); using the input format")
            self._step("installTap", inp.installTapOnBus_bufferSize_format_block_, 0, 1024, None, tap)
        self._step("prepare", engine.prepare)
        self._step("start engine", engine.startAndReturnError_, None)
        self.running = True
        try:
            node.play()
        except Exception as e:
            raise RuntimeError(f"voice processing: player start failed: {e}") from e
        self._watch_config(engine)
        # safety net: if the tap delivers no audio, fail now (the Listener falls back to the echo gate)
        # instead of leaving a deaf microphone
        import time as _time
        t0 = _time.monotonic()
        while self.buffers == 0 and _time.monotonic() - t0 < FIRST_AUDIO_TIMEOUT:
            _time.sleep(0.05)
        if self.buffers == 0:
            raise RuntimeError(f"voice processing: no audio within {FIRST_AUDIO_TIMEOUT:.0f} s")
        self.sink = PlaybackSink(self.player)
        self.sink_port = self.sink.start()

    def set_echo_ref(self, ref):
        """6.3: tee everything this engine plays into the echo gate's reference."""
        if self.sink is not None and ref is not None and not getattr(self.sink.player, "ref", None):
            import echo_guard
            self.sink.player = echo_guard.TeePlayer(self.sink.player, ref)

    def _watch_config(self, engine):
        try:
            from Foundation import NSNotificationCenter

            def changed(_note):
                self.failed = True
                log("voice processing: audio configuration changed; reopening")
            self._observer = NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
                self._ns.config_change, engine, None, changed)
        except Exception as e:
            log(f"voice processing: can't watch for device changes ({e})")

    def _on_buffer(self, buffer):
        self.buffers += 1
        n = int(buffer.frameLength())
        if n <= 0:
            return
        fmt = buffer.format()
        sr = float(fmt.sampleRate())
        ch = max(1, int(fmt.channelCount()))
        ptr = _channel_ptr(buffer, self._ns)
        if fmt.isInterleaved() and ch > 1:
            raw = np.ctypeslib.as_array(ptr[0], shape=(n * ch,))[::ch]
        else:
            raw = np.ctypeslib.as_array(ptr[0], shape=(n,))
        samples = np.array(raw, dtype=np.float32)       # copy: the buffer is reused after we return
        if self.resampler is None or self._resampler_sr != sr:
            self.resampler, self._resampler_sr = Resampler(sr, self.samplerate), sr
        self.emit(_to_mono16k(samples, sr, self.resampler))

    def emit(self, samples16k):
        """Feed 16 kHz mono samples; calls the callback once per full block (also used by tests)."""
        for frame in self.chunker.push(samples16k):
            self.callback(frame, len(frame), None, None)

    def stop(self):
        if self.sink:
            if hasattr(self.sink.player, "ref") and hasattr(self.sink.player, "close"):
                self.sink.player.close()
            self.sink.close()
            self.sink = None
        if self.input is not None:
            try:
                self.input.removeTapOnBus_(0)
            except Exception:
                pass
        if self.engine is not None and self.running:
            try:
                self.engine.stop()
            except Exception:
                pass
        self.running = False

    def close(self):
        self.stop()
        if self._observer is not None:
            try:
                from Foundation import NSNotificationCenter
                NSNotificationCenter.defaultCenter().removeObserver_(self._observer)
            except Exception:
                pass
            self._observer = None
        if self.input is not None:
            try:
                self.input.setVoiceProcessingEnabled_error_(False, None)
            except Exception:
                pass
        self.engine = self.input = self.player = None
        self.sink_port = None
