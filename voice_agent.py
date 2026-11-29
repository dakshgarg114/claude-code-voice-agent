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
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tts"))
from coreaudio import default_input_id, device_name, reinit_portaudio  # noqa: E402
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

# Tools Claude may use without asking. Anything else is refused (nobody can click "Allow" by voice).
SAFE_TOOLS = {
    "mcp__kokoro-tts__speak", "mcp__kokoro-tts__stop", "mcp__kokoro-tts__list_voices",
    "Read", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite",
}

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


class Transcriber:
    def __init__(self):
        limit_mlx_cache()
        self.lock = threading.Lock()
        self.model = None
        self.last_used = time.monotonic()
        self.load()

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def load(self):
        """(Re)load Parakeet and warm it up. 5.2: called again after an idle unload."""
        from parakeet_mlx import from_pretrained

        with self.lock:
            if self.model is None:
                self.model = from_pretrained(STT_MODEL)
        self.transcribe(np.zeros(SR // 2, dtype=np.float32), release=True)  # warm up

    def transcribe(self, audio: np.ndarray, release: bool = False) -> str:
        """release=True (final transcripts): empty MLX's buffer cache afterwards."""
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel

        # older parakeet-mlx wrapped get_logmel in an unbounded lru_cache that would keep every
        # utterance in RAM forever; call the undecorated function. Input must be float32.
        logmel = getattr(get_logmel, "__wrapped__", get_logmel)
        with self.lock:
            self.last_used = time.monotonic()
            if self.model is None:
                raise RuntimeError("speech recognition is unloaded")
            try:
                mel = logmel(mx.array(audio.astype(np.float32)), self.model.preprocessor_config)
                text = self.model.generate(mel)[0].text.strip()
                del mel
                return text
            finally:
                if release:
                    mx.clear_cache()

    def unload(self):
        """5.2: drop the model and free its GPU memory."""
        with self.lock:
            self.model = None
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
                 aec_mode="off", stream_factory=None, on_aec_sink=None, denoise=False):
        """on_partial(audio): called every PARTIAL_EVERY_S with the utterance so far (live text).
        needed_silence(audio) -> seconds: asked at each pause (smart end of turn); None = fixed.
        barge_in: keep listening while Claude speaks and call on_barge_in() when the user talks
        over it (echo-gated); off = half duplex (the mic is ignored while Claude speaks).
        aec_mode (4.9, already resolved by app/aec.resolve_mode): "vpio" captures through Apple's
        voice-processing echo canceller (falls back to the sounddevice stream + echo gate if that
        fails), "gate" / "off" use the sounddevice stream. stream_factory(kind, callback) -> stream
        (kind "vpio" or "sd") is a test hook. on_aec_sink(port | None): the vpio stream's playback
        sink opened / closed (the app points the TTS at it). denoise (5.3): RNNoise background-noise
        reduction on every frame before the VAD (app/denoise.py); after the echo canceller."""
        import torch
        from silero_vad import load_silero_vad

        torch.set_num_threads(1)
        self.torch = torch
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

    def _on_audio(self, data, *_):
        mono = data[:, 0].copy()
        self.level = min(1.0, float(np.sqrt(np.mean(mono ** 2))) * 8)
        self.frames.put(mono)

    def start(self):
        with self._dev_lock:
            if self.stream:
                return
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
                print(f"barge-in echo cancellation: voice processing failed ({e}); using the echo gate",
                      file=sys.stderr, flush=True)
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                self._vpio_failed = True     # not retried until the mode changes
            else:
                self._dev_id, self.stream, self.aec_active = dev, stream, "vpio"
                print("barge-in echo cancellation: vpio", file=sys.stderr, flush=True)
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
        """Item 4: when the macOS default input changes (e.g. AirPods connect), move the mic to it."""
        while True:
            time.sleep(1.0)
            dev = default_input_id()
            failed = getattr(self.stream, "failed", False) is True   # 4.9: vpio engine lost its device
            if not failed and (dev is None or dev == self._dev_id):
                continue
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
        pre_roll = collections.deque(maxlen=int(PRE_ROLL_S / FRAME_S))
        utter: list[np.ndarray] = []
        in_speech, voiced, silent = False, 0, 0
        muted_until = 0.0
        pending = np.zeros(0, dtype=np.float32)
        pending_raw = np.zeros(0, dtype=np.float32)   # 5.3: the original audio, paired with `pending`
        raw_q = np.zeros(0, dtype=np.float32)         # original samples the denoiser still holds
        partial_frames = max(1, int(PARTIAL_EVERY_S / FRAME_S))
        barge_frames = max(1, int(BARGE_S / FRAME_S))
        barge_run = 0
        echo_levels = collections.deque(maxlen=int(ECHO_WINDOW_S / FRAME_S))
        warmup = int(ECHO_WARMUP_S / FRAME_S)
        needed = None           # frames of silence this pause needs (smart end of turn)

        def reset():
            nonlocal utter, in_speech, voiced, silent, barge_run, needed
            utter, in_speech, voiced, silent, barge_run, needed = [], False, 0, 0, 0, None
            self.hearing = False
            pre_roll.clear()
            if self.vad is not None:
                self.vad.reset_states()

        def begin(frames):
            nonlocal utter, in_speech, voiced, silent, needed
            in_speech, utter, voiced, silent, needed = True, frames, 1, 0, None
            self.hearing = True
            self.on_speech_start()

        while True:
            frame_in = self.frames.get()
            if self._reset_pending:
                self._reset_pending = False
                pending = np.zeros(0, dtype=np.float32)
                pending_raw = raw_q = np.zeros(0, dtype=np.float32)
                if self._denoiser is not None:
                    self._denoiser.reset()
                reset()
                if not self.stream:
                    continue
            # 5.3: the VAD (and barge-in) decide on the denoised audio; the utterance sent to speech
            # recognition is the original audio (Parakeet copes with noise better than with RNNoise's
            # artefacts: measured in tests/noise_test.py), unless denoise_stt is set.
            den = self._denoise(frame_in)
            if den is frame_in:
                raw = frame_in
                raw_q = raw_q[:0]
            else:
                raw_q = np.concatenate([raw_q, frame_in])
                raw, raw_q = raw_q[:len(den)], raw_q[len(den):]
                if getattr(self, "denoise_stt", False):
                    raw = den
            pending = np.concatenate([pending, den])
            pending_raw = np.concatenate([pending_raw, raw])
            while len(pending) >= FRAME:
                frame, pending = pending[:FRAME], pending[FRAME:]
                keep_frame, pending_raw = pending_raw[:FRAME], pending_raw[FRAME:]

                now = time.monotonic()
                if self.is_speaking():
                    muted_until = now + ECHO_GUARD_S
                echo = now < muted_until
                if not echo and echo_levels:
                    echo_levels.clear()
                if echo and not self.barge_in:
                    # Half duplex: drop mic audio while Claude talks, plus a short echo tail.
                    if in_speech or pre_roll:
                        reset()
                    continue

                self.last_frame = time.monotonic()
                prob = self._ensure_vad()(self.torch.from_numpy(frame), SR).item()
                if not in_speech:
                    pre_roll.append(keep_frame)
                    if echo:
                        # Barge-in: Claude is talking. Only a confident voice clearly louder than
                        # Claude's own echo counts, for BARGE_S in a row.
                        rms = float(np.sqrt(np.mean(frame ** 2)))
                        ready = len(echo_levels) >= warmup
                        if ready:
                            self.echo_floor = float(np.percentile(echo_levels, 90))
                        ratio = VPIO_BARGE_RATIO if getattr(self, "aec_active", "") == "vpio" else BARGE_RATIO
                        loud = ready and rms > max(self.echo_floor * ratio, BARGE_MIN_RMS)
                        if not (prob >= BARGE_PROB and loud):
                            echo_levels.append(rms)   # the user's own voice doesn't raise the floor
                        barge_run = barge_run + 1 if (prob >= BARGE_PROB and loud) else 0
                        if barge_run >= barge_frames:
                            barge_run = 0
                            begin(list(pre_roll))
                            muted_until = 0.0
                            self.on_barge_in()
                        continue
                    if prob >= START_PROB:
                        begin(list(pre_roll))
                    continue

                utter.append(keep_frame)
                if prob >= START_PROB:
                    voiced += 1
                    silent, needed = 0, None
                elif prob < STOP_PROB:
                    silent += 1

                if self.on_partial and len(utter) % partial_frames == 0 and silent == 0:
                    self.on_partial(np.concatenate(utter))

                too_long = len(utter) * FRAME_S >= MAX_UTTERANCE_S
                if silent >= self.silence_frames and not too_long and self.needed_silence:
                    if needed is None:  # first check at this pause: does it sound finished?
                        keep = len(utter) - max(silent - int(0.2 / FRAME_S), 0)
                        try:
                            secs = float(self.needed_silence(np.concatenate(utter[:keep])))
                        except Exception:
                            secs = 0.0
                        needed = max(self.silence_frames, int(secs / FRAME_S))
                    if silent < needed:
                        continue
                if silent >= self.silence_frames or too_long:
                    if voiced * FRAME_S >= MIN_SPEECH_S:
                        # trim most of the trailing silence before sending
                        keep = len(utter) - max(silent - int(0.2 / FRAME_S), 0)
                        self.on_utterance(np.concatenate(utter[:keep]))
                    reset()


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
        env={"ENABLE_TOOL_SEARCH": "false"},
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
