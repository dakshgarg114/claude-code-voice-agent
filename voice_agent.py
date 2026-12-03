"""Voice agent: talk to Claude Code, hear it answer.

  mic -> Silero VAD (ends your turn after 1 s of silence) -> Parakeet TDT 0.6B (speech to text)
      -> Claude Code (Agent SDK, one continuous session) -> kokoro-tts MCP (speaks the reply)

The mic is ignored while Claude is speaking, so it never hears itself (half duplex).

  .venv/bin/python voice_agent.py                     # talk
  .venv/bin/python voice_agent.py --cwd ~/code/app    # Claude Code works in that project
  .venv/bin/python voice_agent.py --text              # type instead of talking
"""

import argparse
import asyncio
import collections
import os
import queue
import sys
import tempfile
import threading
import time
import types
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tts"))
from coreaudio import default_input_id, default_output_id, device_name, reinit_portaudio  # noqa: E402
DEFAULT_TTS_DIR = HERE / "tts"
STT_MODEL = "mlx-community/parakeet-tdt-0.6b-v2"

SR = 16000
FRAME = 512                 # Silero VAD frame at 16 kHz (32 ms)
FRAME_S = FRAME / SR
START_PROB = 0.5            # speech starts above this
STOP_PROB = 0.35            # counts as silence below this
MIN_SPEECH_S = 0.25         # ignore clicks / coughs shorter than this
MAX_UTTERANCE_S = 60.0
PRE_ROLL_S = 0.3            # audio kept from just before speech was detected
ECHO_GUARD_S = 0.4          # keep ignoring the mic this long after Claude stops talking
PARTIAL_EVERY_S = 0.4       # live transcription: re-transcribe the growing utterance this often
# Barge-in (talking over Claude): while it speaks, the mic also hears its voice, so a stricter test
# is used: confident VAD AND louder than the running echo level, for a quarter of a second.
BARGE_PROB = 0.85
BARGE_RATIO = 2.5           # mic level must be this many times the echo floor
BARGE_MIN_RMS = 0.01
BARGE_S = 0.25
ECHO_WINDOW_S = 1.5         # echo level = 90th percentile of the mic level over this window...
ECHO_WARMUP_S = 0.5         # ...and no barge-in until this much of Claude's voice has been heard
VPIO_BARGE_RATIO = 2.0      # 4.9: with voice-processing echo cancellation the echo is mostly removed
# 6.3: the gate is now app/echo_guard.py (reference-based); these are its vote and confirm windows
VOTE_FRAMES = 14            # barge-in: of the last ~0.45 s of frames...
VOTE_NEED = 5               # ...at least ~0.16 s are clearly the user (louder than the predicted echo)
CONFIRM_S = 0.7             # audio given to the quick transcript check (confirm_barge)

# Tools Claude may use without asking. Anything else is refused (nobody can click "Allow" by voice).
SAFE_TOOLS = {
    "mcp__kokoro-tts__speak", "mcp__kokoro-tts__stop", "mcp__kokoro-tts__list_voices",
    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite",
}

# ENABLE_TOOL_SEARCH: load the speak tool up front (saves a round trip per session).
# 8.2: ENABLE_CLAUDEAI_MCP_SERVERS=false: no claude.ai connectors (Gmail, Claude Docs...) in CVA sessions;
# the user's own servers (`claude mcp add`, user/project/local scope) still load.
MAX_BUFFER = 32 * 1024 * 1024   # 8.6: the SDK's JSON line buffer (default 1 MB; a PNG read exceeded it)
CLAUDE_ENV = {"ENABLE_TOOL_SEARCH": "false", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}

VOICE_PROMPT = """\
# Voice mode
You are being used as a hands-free voice assistant. The user talks; their words reach you through \
speech recognition, so expect small transcription errors and interpret them sensibly. The user is \
listening, not reading the screen.

How to answer:
- Every turn, say your answer out loud with mcp__kokoro-tts__speak. That spoken text IS your reply.
- Keep it short and conversational: usually one to three sentences, under about 40 words, unless the \
user asks for more detail.
- Speak like a person: no markdown, code, file paths, URLs, or lists. Round numbers. If something can \
only be shown (code, a long list), say briefly what you did or found.
- Written text output is shown in small print under the spoken reply. Use it ONLY for things that \
can't be spoken well: file names and paths, code, commands, URLs, exact numbers, lists or tables. \
Never repeat or summarise what you said out loud, and don't comment on the speech tool's result. \
If there is nothing like that to show, write nothing.
- For tasks that take a while, first speak a few words like "On it", then do the work, then speak the result.
- If the request is unclear, ask one short question out loud. For a choice between options, you may \
use AskUserQuestion: the user sees the options and can answer by voice ("option two") or click.
- Before a tool that may need the user's approval, say briefly what you want to do; the user answers \
the popup by saying yes or no. If a tool is refused, say so out loud and don't retry it.
- In the app, the user can also control the app itself by voice through your mcp__app__ tools \
(rename, switch, start or delete chats, change settings and tool permissions, mic on/off, open \
sidebar panels, replay a message). Use them when asked; say briefly what you did.
"""

DIM, BOLD, CYAN, GREEN, RESET = "\033[2m", "\033[1m", "\033[36m", "\033[32m", "\033[0m"


def status(msg: str):
    print(f"{DIM}{msg}{RESET}", flush=True)


# ---------------------------------------------------------------- speech to text


# 5.1: MLX keeps freed GPU buffers in a cache for reuse, with no size limit by default. Live
# transcription runs Parakeet every 0.4 s on inputs of a new length each time, so almost no buffer is
# ever reused and the cache grew by ~2 GB a minute while talking (12 GB "IOAccelerator" footprint after
# a few hours). Cap the cache, and empty it after each final transcript and when the models go idle.
MLX_CACHE_LIMIT_MB = 256


def limit_mlx_cache(mb: int = MLX_CACHE_LIMIT_MB):
    import mlx.core as mx

    mx.set_cache_limit(int(mb) * 2**20)


def clear_mlx_cache():
    try:
        import mlx.core as mx

        mx.clear_cache()
    except Exception:
        pass


def _librosa_fallback():
    """9.2: parakeet-mlx imports librosa only for its mel filterbank. The release app doesn't ship librosa
    (it needs numba + llvmlite, ~150 MB): app/shims/librosa provides that one function in numpy. Added at
    the END of sys.path, so a real librosa (CVA Dev's venv) still wins."""
    import importlib.util

    shims = str(HERE / "app" / "shims")
    if shims in sys.path:
        return
    try:
        missing = importlib.util.find_spec("librosa") is None
    except (ImportError, ValueError):
        missing = True
    if missing:
        sys.path.append(shims)


class Transcriber:
    """Speech recognition. 10.3: one pluggable backend (app/stt_models.py: Parakeet or Whisper) at a time;
    `repo` picks it (default STT_MODEL). The interface the engine uses is unchanged."""

    def __init__(self, repo: str | None = None, load: bool = True):
        limit_mlx_cache()
        self.lock = threading.Lock()
        self.repo = repo or STT_MODEL
        self.backend = _app_module("stt_models").make_backend(self.repo)
        self.last_used = time.monotonic()
        if load:
            self.load()

    @property
    def loaded(self) -> bool:
        return self.backend.loaded

    @property
    def model(self):
        return self.backend.model

    def meta(self) -> dict:
        return self.backend.meta()

    def set_custom_words(self, words):
        """10.4: Whisper models get them as the initial prompt; Parakeet ignores them here."""
        self.backend.set_custom_words(words)

    def load(self):
        """(Re)load the model and warm it up. 5.2: called again after an idle unload."""
        _librosa_fallback()
        with self.lock:
            if not self.backend.loaded:
                self.backend.load()
        self.transcribe(np.zeros(SR // 2, dtype=np.float32), release=True)  # warm up

    def transcribe(self, audio: np.ndarray, release: bool = False) -> str:
        """release=True (final transcripts): empty MLX's buffer cache afterwards."""
        import mlx.core as mx
        with self.lock:
            self.last_used = time.monotonic()
            if not self.backend.loaded:
                raise RuntimeError("speech recognition is unloaded")
            try:
                return self.backend.transcribe(audio)
            finally:
                if release:
                    mx.clear_cache()

    def unload(self):
        """5.2: drop the model and free its GPU memory."""
        with self.lock:
            self.backend.unload()
        import gc

        gc.collect()
        clear_mlx_cache()


# ---------------------------------------------------------------- microphone + end-of-turn detection


def _app_module(name: str):
    """app/<name>.py, importable whether or not app/ is on sys.path."""
    if name in sys.modules:
        return sys.modules[name]
    import importlib
    import importlib.util

    try:
        return importlib.import_module(name)
    except ImportError:
        spec = importlib.util.spec_from_file_location(name, HERE / "app" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod


def _aec_module():
    """app/aec.py (4.9)."""
    return _app_module("aec")


def _default_stream_factory(kind, callback):
    """kind "vpio": AVAudioEngine with voice processing (app/aec.py); "sd": sounddevice."""
    if kind == "vpio":
        return _aec_module().VPIOInput(callback, samplerate=SR, blocksize=FRAME)
    import sounddevice as sd

    return sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME, callback=callback)


class Listener:
    """Captures the mic, runs Silero VAD, and emits one audio array per user turn."""

    def __init__(self, on_utterance, silence_s: float, is_speaking, on_speech_start=None,
                 on_partial=None, needed_silence=None, barge_in=False, on_barge_in=None,
                 aec_mode="off", stream_factory=None, on_aec_sink=None, denoise=False,
                 echo_ref=None, confirm_barge=None):
        """on_partial(audio): called every PARTIAL_EVERY_S with the utterance so far (live text).
        needed_silence(audio) -> seconds: asked at each pause (smart end of turn); None = fixed.
        barge_in: keep listening while Claude speaks and call on_barge_in() when the user talks
        over it (echo-gated); off = half duplex (the mic is ignored while Claude speaks).
        aec_mode (4.9, already resolved by app/aec.resolve_mode): "vpio" captures through Apple's
        voice-processing echo canceller (falls back to the sounddevice stream + echo gate if that
        fails), "gate" / "off" use the sounddevice stream. stream_factory(kind, callback) -> stream
        (kind "vpio" or "sd") is a test hook. on_aec_sink(port | None): the vpio stream's playback
        sink opened / closed (the app points the TTS at it). denoise (5.3): RNNoise background-noise
        reduction on every frame before the VAD (app/denoise.py); after the echo canceller.
        echo_ref (6.3): app/echo_guard.EchoReference of what is being played (the barge-in gate
        predicts Claude's echo from it); confirm_barge(audio, t0, t1, delay) -> bool: quick transcript
        check of a barge-in candidate heard between t0 and t1 (False = it was Claude's own voice)."""
        # 9.2: Silero VAD in numpy (app/vad_np.py, same weights and outputs as the torch model): no torch
        load_silero_vad = _app_module("vad_np").load_silero_vad
        self._load_silero = load_silero_vad
        self.vad = load_silero_vad()
        self.last_frame = time.monotonic()   # 5.2: when the VAD last processed audio
        self.on_utterance = on_utterance
        self.silence_frames = int(silence_s / FRAME_S)
        self.is_speaking = is_speaking
        self.on_speech_start = on_speech_start or (lambda: status("… hearing you"))
        self.frames: queue.Queue[np.ndarray] = queue.Queue()
        self.stream = None
        self.hearing = False    # True while the user is mid-utterance
        self.level = 0.0        # mic loudness of the latest block, 0..1 (for a UI meter)
        self._thread = None
        self._reset_pending = False
        self._dev_lock = threading.RLock()
        self._dev_thread = None
        self._dev_id = None     # CoreAudio id of the input the stream was opened on
        self.on_partial = on_partial
        self.needed_silence = needed_silence
        self.barge_in = barge_in
        self.on_barge_in = on_barge_in or (lambda: None)
        self.echo_floor = 0.0   # running mic level while Claude speaks (its voice through the mic)
        self.aec_mode = aec_mode or "off"
        self.aec_active = "gate" if self.aec_mode == "vpio" else self.aec_mode   # until vpio opens
        self.stream_factory = stream_factory
        self.on_aec_sink = on_aec_sink
        self._vpio_failed = False
        self.denoise = bool(denoise)
        self.denoise_stt = False     # 5.3: True = speech recognition also gets the denoised audio
        self._denoiser = None
        self.echo_ref = echo_ref
        self.confirm_barge = confirm_barge
        self._echo_gate = None
        self.barges = 0              # 6.3: barge-ins so far, and candidates the transcript rejected
        self.barge_rejected = 0
        self.now_t = time.monotonic()

    def _denoise(self, frame: np.ndarray) -> np.ndarray:
        """5.3: noise reduction (if on and available); any failure turns it off for this stream."""
        if not getattr(self, "denoise", False):
            if getattr(self, "_denoiser", None) is not None:
                self._denoiser = None
            return frame
        try:
            if self._denoiser is None:
                self._denoiser = _app_module("denoise").Denoiser()
            return self._denoiser.process(frame)
        except Exception as e:
            print(f"noise reduction off: {e}", file=sys.stderr, flush=True)
            self.denoise = False
            self._denoiser = None
            return frame

    def unload_vad(self) -> bool:
        """5.2: free the Silero model while no audio is coming in (mic off). It is loaded again
        before the next frame is processed."""
        if self.vad is None or self.stream is not None:
            return False
        self.vad = None
        return True

    def _ensure_vad(self):
        if self.vad is None:
            self.vad = self._load_silero()
        return self.vad

    def _on_audio(self, data, frames=None, time_info=None, status=None):
        mono = data[:, 0].copy()
        self.level = min(1.0, float(np.sqrt(np.mean(mono ** 2))) * 8)
        t_end = time.monotonic()
        try:   # 6.3: when the last sample was captured (the echo gate lines it up with the playback)
            lag = float(time_info.currentTime) - float(time_info.inputBufferAdcTime)
            if 0.0 <= lag < 1.0 and time_info.inputBufferAdcTime:
                t_end = t_end - lag + len(mono) / SR
        except Exception:
            pass
        self.frames.put((t_end, mono))

    def start(self):
        with self._dev_lock:
            if self.stream:
                return
            self._vpio_failed = False        # 6.3: each time the mic opens, voice processing gets a new try
            self._open_stream()
        if not self._thread:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        if not self._dev_thread:
            self._dev_thread = threading.Thread(target=self._follow_default_device, daemon=True)
            self._dev_thread.start()

    def _open_stream(self):
        """Open the mic on the CURRENT macOS default input. PortAudio caches the device list when it
        initialises, so if the default changed since then, re-initialise it first (no streams are
        open in this process at that point)."""
        factory = getattr(self, "stream_factory", None) or _default_stream_factory
        mode = getattr(self, "aec_mode", "off")
        dev = default_input_id()
        if mode == "vpio" and not getattr(self, "_vpio_failed", False):
            stream = None
            try:   # 4.9: echo-cancelled capture; the TTS is routed through the same engine
                stream = factory("vpio", self._on_audio)
                stream.start()
            except Exception as e:
                try:
                    devs = _aec_module().device_summary()
                except Exception:
                    devs = "devices unknown"
                print(f"barge-in echo cancellation: voice processing failed ({e}; {devs}); using the echo gate "
                      "(retried when the input or output device changes)", file=sys.stderr, flush=True)
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                self._vpio_failed = True     # not retried until the mode changes
            else:
                self._dev_id, self.stream, self.aec_active = dev, stream, "vpio"
                print("barge-in echo cancellation: vpio", file=sys.stderr, flush=True)
                if getattr(self, "echo_ref", None) is not None and hasattr(stream, "set_echo_ref"):
                    try:
                        stream.set_echo_ref(self.echo_ref)     # 6.3: the gate also sees what vpio plays
                    except Exception as e:
                        print(f"echo reference (vpio): {e}", file=sys.stderr, flush=True)
                self._aec_sink(getattr(stream, "sink_port", None))
                return
        if dev is not None and dev != self._dev_id and self._dev_id is not None:
            reinit_portaudio()
        self._dev_id = dev
        self.aec_active = "off" if mode == "off" else "gate"
        self.stream = factory("sd", self._on_audio)
        self.stream.start()

    def _aec_sink(self, port):
        cb = getattr(self, "on_aec_sink", None)
        if cb:
            try:
                cb(port)
            except Exception as e:
                print(f"aec sink callback: {e}", file=sys.stderr)

    def set_aec_mode(self, mode: str):
        """4.9: switch echo handling ("vpio" / "gate" / "off"). The open stream is reopened only
        when the capture path changes (vpio <-> sounddevice), so gate <-> off never touches the mic."""
        mode = mode or "off"
        with self._dev_lock:
            old = self.aec_mode
            self.aec_mode, self._vpio_failed = mode, False
            if (old == "vpio") == (mode == "vpio"):
                if mode != "vpio":
                    self.aec_active = "off" if mode == "off" else "gate"
                return
            if not self.stream:
                self.aec_active = "gate" if mode == "vpio" else mode
                return
            self._close_stream()
            try:
                self._open_stream()
            except Exception as e:
                status(f"  mic: could not reopen: {e}")

    def _close_stream(self):
        if self.stream:
            if getattr(self.stream, "sink_port", None):
                self._aec_sink(None)         # TTS back to the speakers before the engine stops
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _follow_default_device(self):
        """Item 4: when the macOS default input changes (e.g. AirPods connect), move the mic to it.
        6.3: a voice-processing start that failed is retried when the input OR output changes (it
        fails when they don't pair up, e.g. AirPods mic with the Mac speakers)."""
        out_id = default_output_id()
        while True:
            time.sleep(1.0)
            dev = default_input_id()
            out = default_output_id()
            retry_vpio = False
            if out is not None and out != out_id:
                out_id = out
                if getattr(self, "aec_mode", "off") == "vpio" and getattr(self, "_vpio_failed", False):
                    self._vpio_failed, retry_vpio = False, True
            failed = getattr(self.stream, "failed", False) is True   # 4.9: vpio engine lost its device
            if retry_vpio and self.stream and dev == self._dev_id:
                with self._dev_lock:
                    if self.stream:
                        status("  mic: output device changed, trying voice processing again")
                        self._close_stream()
                        try:
                            self._open_stream()
                        except Exception as e:
                            status(f"  mic: could not reopen: {e}")
                continue
            if not failed and (dev is None or dev == self._dev_id):
                continue
            self._vpio_failed = False
            with self._dev_lock:
                if not self.stream:
                    continue                 # reopened on the new default by the next start()
                if failed and (dev is None or dev == self._dev_id):
                    status("  mic: audio configuration changed, reopening")
                else:
                    status(f"  mic: default input changed to {device_name(dev) or dev}")
                self._close_stream()
                try:
                    self._open_stream()
                except Exception as e:
                    status(f"  mic: could not open the new input: {e}")
                    self._dev_id = dev

    def stop(self):
        """Close the mic (the macOS mic indicator goes off) and drop any half-heard turn."""
        with self._dev_lock:
            self._close_stream()
        self.level = 0.0
        while not self.frames.empty():  # drop audio captured before the mic was closed
            try:
                self.frames.get_nowait()
            except queue.Empty:
                break
        self._reset_pending = True

    def _run(self):
        """The VAD thread: frames from the mic queue (plain arrays, or (t_end, array) from the
        stream callbacks) go through process()."""
        while True:
            item = self.frames.get()
            if isinstance(item, tuple):
                t_end, block = item
            else:
                t_end, block = None, item
            self.process(block, t_end)

    def _new_state(self):
        st = types.SimpleNamespace()
        st.pre_roll = collections.deque(maxlen=int(PRE_ROLL_S / FRAME_S))
        st.utter, st.in_speech, st.voiced, st.silent = [], False, 0, 0
        st.muted_until = 0.0
        st.pending = np.zeros(0, dtype=np.float32)
        st.pending_raw = np.zeros(0, dtype=np.float32)   # 5.3: the original audio, paired with `pending`
        st.raw_q = np.zeros(0, dtype=np.float32)         # original samples the denoiser still holds
        st.partial_frames = max(1, int(PARTIAL_EVERY_S / FRAME_S))
        st.needed = None           # frames of silence this pause needs (smart end of turn)
        # 6.3 barge-in
        st.votes = collections.deque(maxlen=VOTE_FRAMES)
        st.barge_buf = collections.deque(maxlen=int(2.0 / FRAME_S))   # raw frames while Claude speaks
        st.run_start = None        # index in barge_buf (counted from the end) where the user started
        st.cooldown_until = 0.0
        st.was_echo = False
        return st

    def _reset_turn(self):
        st = self._st
        st.utter, st.in_speech, st.voiced, st.silent, st.needed = [], False, 0, 0, None
        st.votes.clear()
        st.run_start = None
        self.hearing = False
        st.pre_roll.clear()
        if self.vad is not None:
            self.vad.reset_states()

    def _begin(self, frames):
        st = self._st
        st.in_speech, st.utter, st.voiced, st.silent, st.needed = True, frames, 1, 0, None
        self.hearing = True
        self.on_speech_start()

    def _gate(self):
        if self._echo_gate is None or self._echo_gate.ref is not self.echo_ref:
            eg = _app_module("echo_guard")
            if self.echo_ref is None:
                self.echo_ref = eg.EchoReference()
            self._echo_gate = eg.EchoGate(self.echo_ref, FRAME_S)
        return self._echo_gate

    def process(self, block: np.ndarray, t_end: float | None = None):
        """Process one block of mic audio (16 kHz mono). t_end: time.monotonic() when its last
        sample was captured (None = now). Tests call this directly with simulated times."""
        st = getattr(self, "_st", None)
        if st is None:
            st = self._st = self._new_state()
        if self._reset_pending:
            self._reset_pending = False
            st.pending = np.zeros(0, dtype=np.float32)
            st.pending_raw = st.raw_q = np.zeros(0, dtype=np.float32)
            if self._denoiser is not None:
                self._denoiser.reset()
            self._reset_turn()
            if not self.stream:
                return
        if t_end is None:
            t_end = time.monotonic()
        # 5.3: the VAD (and barge-in) decide on the denoised audio; the utterance sent to speech
        # recognition is the original audio (Parakeet copes with noise better than with RNNoise's
        # artefacts: measured in tests/noise_test.py), unless denoise_stt is set.
        frame_in = block
        den = self._denoise(frame_in)
        if den is frame_in:
            raw = frame_in
            st.raw_q = st.raw_q[:0]
        else:
            st.raw_q = np.concatenate([st.raw_q, frame_in])
            raw, st.raw_q = st.raw_q[:len(den)], st.raw_q[len(den):]
            if getattr(self, "denoise_stt", False):
                raw = den
        st.pending = np.concatenate([st.pending, den])
        st.pending_raw = np.concatenate([st.pending_raw, raw])
        while len(st.pending) >= FRAME:
            frame, st.pending = st.pending[:FRAME], st.pending[FRAME:]
            keep_frame, st.pending_raw = st.pending_raw[:FRAME], st.pending_raw[FRAME:]
            self._frame(frame, keep_frame, t_end - len(st.pending) / SR)

    def _frame(self, frame, keep_frame, t):
        st = self._st
        self.now_t = t
        now = t
        if self.is_speaking():
            st.muted_until = now + ECHO_GUARD_S
        echo = now < st.muted_until
        ref = self.echo_ref
        if ref is not None and ref.audio_until() > now - ECHO_GUARD_S:
            echo = True                  # 6.3: audio we sent is still coming out of the speakers
        if not echo and st.was_echo:
            st.was_echo = False
            st.votes.clear()
            st.run_start = None
            st.barge_buf.clear()
            if self._echo_gate is not None:
                self._echo_gate.turn_end()
        if echo and not self.barge_in:
            # Half duplex: drop mic audio while Claude talks, plus a short echo tail.
            if st.in_speech or st.pre_roll:
                self._reset_turn()
            return

        self.last_frame = time.monotonic()
        prob = float(self._ensure_vad()(frame, SR))
        if not st.in_speech:
            st.pre_roll.append(keep_frame)
            if echo:
                st.was_echo = True
                self._barge_frame(frame, keep_frame, prob, now)
                return
            if self.barge_in:
                self._gate().quiet_frame(keep_frame)     # 6.3: the room's own noise level
            if prob >= START_PROB:
                self._begin(list(st.pre_roll))
            return

        st.utter.append(keep_frame)
        if prob >= START_PROB:
            st.voiced += 1
            st.silent, st.needed = 0, None
        elif prob < STOP_PROB:
            st.silent += 1

        if self.on_partial and len(st.utter) % st.partial_frames == 0 and st.silent == 0:
            self.on_partial(np.concatenate(st.utter))

        too_long = len(st.utter) * FRAME_S >= MAX_UTTERANCE_S
        if st.silent >= self.silence_frames and not too_long and self.needed_silence:
            if st.needed is None:  # first check at this pause: does it sound finished?
                keep = len(st.utter) - max(st.silent - int(0.2 / FRAME_S), 0)
                try:
                    secs = float(self.needed_silence(np.concatenate(st.utter[:keep])))
                except Exception:
                    secs = 0.0
                st.needed = max(self.silence_frames, int(secs / FRAME_S))
            if st.silent < st.needed:
                return
        if st.silent >= self.silence_frames or too_long:
            if st.voiced * FRAME_S >= MIN_SPEECH_S:
                # trim most of the trailing silence before sending
                keep = len(st.utter) - max(st.silent - int(0.2 / FRAME_S), 0)
                self.on_utterance(np.concatenate(st.utter[:keep]))
            self._reset_turn()

    def _barge_frame(self, frame, keep_frame, prob, now):
        """6.3: Claude is talking (or its echo is still in the room). Barge-in only when most of the
        last ~0.45 s is confidently speech clearly louder than Claude's predicted echo (app/
        echo_guard.py), confirmed by a quick transcript when speech recognition is loaded."""
        st = self._st
        gate = self._gate()
        st.barge_buf.append(keep_frame)
        if now < st.cooldown_until:
            return
        user = gate.user_frame(now, keep_frame, prob)
        self.echo_floor = float(np.sqrt(gate.last.get("echo", 0.0))) if gate.mode == "ref" else gate.level_floor
        st.votes.append(user)
        if user and st.run_start is None:
            st.run_start = 0
        if st.run_start is not None:
            st.run_start += 1
            if sum(st.votes) == 0:
                st.run_start = None
                gate.drop_candidate()
                return
        if sum(st.votes) < VOTE_NEED:
            return
        n = min(len(st.barge_buf), st.run_start + int(0.2 / FRAME_S))
        confirm = getattr(self, "confirm_barge", None)
        if confirm is not None and n * FRAME_S < CONFIRM_S and st.run_start * FRAME_S < 1.2:
            return                       # a little more audio for the transcript check
        audio = list(st.barge_buf)[-n:]
        ok = True
        if confirm is not None:
            try:
                ok = bool(confirm(np.concatenate(audio), now - n * FRAME_S, now, gate.delay))
            except Exception as e:
                print(f"barge-in check failed ({e}); trusting the echo gate", file=sys.stderr, flush=True)
                ok = True
        gate.candidate_done(confirmed=ok)
        st.votes.clear()
        st.run_start = None
        if not ok:
            st.cooldown_until = now + 0.3
            self.barge_rejected += 1
            return
        self.barges += 1
        self._begin(audio)
        st.muted_until = 0.0
        st.barge_buf.clear()
        self.on_barge_in()


# ---------------------------------------------------------------- Claude Code


def tts_python(tts_dir) -> str:
    own = Path(tts_dir) / ".venv" / "bin" / "python"
    return str(own) if own.exists() else sys.executable


def build_options(args, state_file: str, stop_file: str | None = None, resume: str | None = None,
                  sink_file: str | None = None):
    from claude_agent_sdk import ClaudeAgentOptions, PermissionResultAllow, PermissionResultDeny

    allowed = SAFE_TOOLS | set(args.allow)

    async def can_use_tool(name, tool_input, _ctx):
        if name in allowed:
            return PermissionResultAllow()
        status(f"  refused tool: {name} (start with --allow {name} to permit)")
        return PermissionResultDeny(message=f"{name} is not allowed in voice mode. "
                                            f"Tell the user out loud you can't do that here.")

    tts_env = {"KOKORO_STATE_FILE": state_file}
    if stop_file:
        tts_env["KOKORO_STOP_FILE"] = stop_file
    if sink_file:
        tts_env["KOKORO_SINK_FILE"] = sink_file   # item 15: speech goes to the phone while it listens
    if args.mute_tts:
        tts_env["KOKORO_MUTE"] = "1"

    return ClaudeAgentOptions(
        cwd=str(Path(args.cwd).expanduser()),
        model=args.model,
        system_prompt={"type": "preset", "preset": "claude_code", "append": VOICE_PROMPT},
        mcp_servers={"kokoro-tts": {
            "type": "stdio",
            "command": tts_python(args.tts_dir),
            "args": [str(Path(args.tts_dir) / "server.py")],
            "env": tts_env,
        }},
        strict_mcp_config=True,  # only this kokoro-tts, not the user-level copy (avoids double voices)
        setting_sources=["user", "project", "local"],
        allowed_tools=sorted(allowed),
        can_use_tool=can_use_tool,
        env=dict(CLAUDE_ENV),
        max_buffer_size=MAX_BUFFER,   # 8.6: big tool results (images) overflowed the SDK's 1 MB default
        resume=resume,  # load the speak tool up front: saves a round trip per session
        permission_mode="bypassPermissions" if getattr(args, "full_access", False) else None,
    )


class Conversation:
    """One long-lived reader over client.receive_messages().

    Every message is handled the moment it arrives, including ones that arrive between user turns
    (e.g. a background task finishing and Claude speaking its result). Turn boundaries come from
    ResultMessages, not from the query call, so a reply can never fall one turn behind.
    """

    def __init__(self, client, on_message=None):
        self.client = client
        self.on_message = on_message or self._print
        self.idle = asyncio.Event()
        self.idle.set()
        self.t0 = time.perf_counter()
        self.first_speak = None
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        from claude_agent_sdk import ResultMessage

        async for msg in self.client.receive_messages():
            if not isinstance(msg, ResultMessage) and self.idle.is_set():
                # Claude started on its own (e.g. a background task finished): a turn we didn't ask for.
                self.idle.clear()
                self.t0, self.first_speak = time.perf_counter(), None
            try:
                self.on_message(msg)
            except Exception as e:  # never let a display bug kill the reader
                status(f"  (display error: {e})")
            if isinstance(msg, ResultMessage):
                self.idle.set()

    async def send(self, text: str, wait: bool = True):
        if not self.idle.is_set():           # a new message interrupts the current turn
            await self.interrupt()
        self.idle.clear()
        self.t0, self.first_speak = time.perf_counter(), None
        await self.client.query(text)
        if wait:
            await self.idle.wait()
        return self.first_speak

    async def interrupt(self, timeout: float = 5.0):
        try:
            await self.client.interrupt()
            await asyncio.wait_for(self.idle.wait(), timeout)
        except Exception:
            self.idle.set()

    def _print(self, msg):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        if isinstance(msg, AssistantMessage):
            if getattr(msg, "parent_tool_use_id", None):
                return  # a subagent's inner messages
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    if block.name == "mcp__kokoro-tts__speak":
                        if self.first_speak is None:
                            self.first_speak = time.perf_counter() - self.t0
                        print(f"{GREEN}{BOLD}Claude:{RESET}{GREEN} {block.input.get('text', '')}{RESET}",
                              flush=True)
                    else:
                        status(f"  [{block.name}]")
                elif isinstance(block, TextBlock) and block.text.strip():
                    status(f"  {block.text.strip()}")
        elif isinstance(msg, ResultMessage):
            spoke = f"spoke after {self.first_speak:.1f}s, " if self.first_speak else "did not speak, "
            status(f"  ({spoke}turn took {time.perf_counter() - self.t0:.1f}s)")


async def run_claude(client, text: str):
    """One-shot helper kept for compatibility: send text and wait for the turn to end."""
    conv = Conversation(client)
    try:
        return await conv.send(text)
    finally:
        conv.task.cancel()


# ---------------------------------------------------------------- main


async def main():
    ap = argparse.ArgumentParser(description="Talk to Claude Code.")
    ap.add_argument("--cwd", default=os.getcwd(), help="project folder Claude Code works in")
    ap.add_argument("--silence", type=float, default=1.0, help="seconds of silence that end your turn")
    ap.add_argument("--model", default=None, help="Claude model (default: Claude Code's default)")
    ap.add_argument("--allow", nargs="*", default=[], help="extra tools to allow, e.g. Edit Write Bash")
    ap.add_argument("--full-access", action="store_true", help="allow every tool (bypassPermissions)")
    ap.add_argument("--tts-dir", default=str(DEFAULT_TTS_DIR), help="folder of the kokoro-tts MCP server")
    ap.add_argument("--text", action="store_true", help="type instead of using the microphone")
    ap.add_argument("--mute-tts", action="store_true", help="don't play speech (testing)")
    ap.add_argument("--say", nargs="*", help="send these lines one by one, then exit (testing)")
    ap.add_argument("--linger", type=float, default=0, help="with --say: keep reading this many seconds after the last turn")
    args = ap.parse_args()

    from claude_agent_sdk import ClaudeSDKClient

    state_file = os.path.join(tempfile.gettempdir(), f"voice-agent-speaking-{os.getpid()}")
    is_speaking = lambda: os.path.exists(state_file)  # noqa: E731
    loop = asyncio.get_running_loop()
    turns: asyncio.Queue[str] = asyncio.Queue()

    listener = None
    if not (args.text or args.say):
        status("loading speech recognition (Parakeet 0.6B)…")
        stt = Transcriber()

        def on_utterance(audio: np.ndarray):
            t = time.perf_counter()
            text = stt.transcribe(audio, release=True)
            if text:
                print(f"{CYAN}{BOLD}You:{RESET}{CYAN} {text}{RESET} "
                      f"{DIM}({len(audio)/SR:.1f}s audio, transcribed in {time.perf_counter()-t:.2f}s){RESET}",
                      flush=True)
                loop.call_soon_threadsafe(turns.put_nowait, text)

        listener = Listener(on_utterance, args.silence, is_speaking)

    status(f"starting Claude Code in {Path(args.cwd).expanduser()}…")
    async with ClaudeSDKClient(options=build_options(args, state_file)) as client:
        conv = Conversation(client)
        if args.say:
            for line in args.say:
                print(f"{CYAN}{BOLD}You:{RESET}{CYAN} {line}{RESET}")
                await conv.send(line)
            if args.linger:
                await asyncio.sleep(args.linger)   # show messages that arrive after the last turn
            return

        if listener:
            listener.start()
            print(f"{BOLD}Listening. Talk to Claude; pause for {args.silence:g}s to send. Ctrl+C to quit.{RESET}")
        else:
            print(f"{BOLD}Type a message and press Enter. Ctrl+C to quit.{RESET}")

            def read_stdin():
                for line in sys.stdin:
                    if line.strip():
                        loop.call_soon_threadsafe(turns.put_nowait, line.strip())

            threading.Thread(target=read_stdin, daemon=True).start()

        while True:
            text = await turns.get()
            # merge anything said while Claude was busy into one turn
            while not turns.empty():
                text += " " + turns.get_nowait()
            # don't wait for the turn to finish: a new message interrupts it (Conversation.send)
            await conv.send(text, wait=False)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print()
