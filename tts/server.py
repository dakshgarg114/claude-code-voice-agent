"""Kokoro TTS MCP server: lets Claude Code speak text aloud on this Mac, streaming.

Tools:
  speak(text, voice?, speed?, interrupt?, wait?)  queue text to be spoken
  stop()                                          stop speaking and clear the queue
  list_voices()                                   available voices

Streaming design:
  generator thread  -> splits text into whole-sentence chunks, synthesises each one, smooths its edges
                       (few-ms fades, soft limiter) and pushes the audio to a buffer
  audio callback    -> pulls from that buffer in real time and plays it
Clean-audio rules (see tts/README.md):
  - a job only starts playing once ~0.5 s of its audio is buffered (or the job is fully generated);
    if generation ever falls behind mid-job, playback pauses cleanly and re-buffers instead of
    playing choppy fragments
  - the output stream uses a safe ~150 ms latency (the old "low" latency was ~24 ms, which glitches
    whenever another thread holds the GIL)
  - the stream always follows the current macOS default output device (CoreAudio is polled, and
    PortAudio is re-initialised when the default changes, even mid-utterance)

English only. Run by Claude Code over stdio. Env: KOKORO_VOICE, KOKORO_SPEED, KOKORO_MUTE,
KOKORO_STATE_FILE, KOKORO_STOP_FILE, KOKORO_SINK_FILE, KOKORO_REF_FILE, KOKORO_LATENCY, KOKORO_PREBUFFER.

Offline render (no speakers):  python server.py --render out.wav "Some text."
"""

import asyncio
import collections
import logging
import os
import queue
import re
import sys
import threading
import time
import warnings
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

warnings.filterwarnings("ignore")
logging.basicConfig(stream=sys.stderr, level=logging.ERROR)  # hides expected phonemizer/voice-mismatch warnings
log = logging.getLogger("kokoro-tts")
log.setLevel(logging.INFO)

import numpy as np
from mcp.server.mcpserver import MCPServer

try:  # importable both as a script inside tts/ and as the tts package from the repo root
    from coreaudio import default_output_id, device_name, reinit_portaudio
except ImportError:  # pragma: no cover
    from tts.coreaudio import default_output_id, device_name, reinit_portaudio
try:
    from remote_sink import RemoteSink
except ImportError:  # pragma: no cover
    from tts.remote_sink import RemoteSink
try:
    from ref_tee import RefTee
except ImportError:  # pragma: no cover
    from tts.ref_tee import RefTee

MODEL_ID = "mlx-community/Kokoro-82M-bf16"
MLX_CACHE_LIMIT_MB = 128


def _clear_mlx_cache():
    try:
        import mlx.core as mx
        mx.clear_cache()
    except Exception:
        pass
SR = 24000  # Kokoro's native rate; the stream is opened at this rate (CoreAudio resamples if needed)
DEFAULT_VOICE = os.environ.get("KOKORO_VOICE", "af_heart")
DEFAULT_SPEED = float(os.environ.get("KOKORO_SPEED", "1.0"))
IDLE_CLOSE_S = 5.0  # close the audio device after this much silence
# Output latency in seconds. ~150 ms gives the audio callback plenty of headroom (GIL, GPU load).
LATENCY_S = float(os.environ.get("KOKORO_LATENCY", "0.15"))
# Audio that must be buffered before a job starts (and before resuming after an underrun).
PREBUFFER_S = float(os.environ.get("KOKORO_PREBUFFER", "0.5"))
DEVICE_POLL_S = 0.5  # how often the default output device is checked while the stream is open
FADE_MS = 4.0        # fade-in/out applied to every generated chunk (no clicks at joins)
LIMIT_T = 0.89       # soft limiter knee: samples above this are compressed smoothly below 1.0
# Optional: a file that exists exactly while speech is being generated or played. A voice agent
# can watch it to ignore its microphone while the assistant talks (prevents hearing itself).
STATE_FILE = os.environ.get("KOKORO_STATE_FILE")
# Optional: KOKORO_MUTE=1 accepts speak() calls but plays nothing (for silent testing).
MUTE = os.environ.get("KOKORO_MUTE") == "1"
# Optional: another process (e.g. the voice-agent app) creates this file to stop speech at once.
STOP_FILE = os.environ.get("KOKORO_STOP_FILE")
# Optional (item 15): while the file named by KOKORO_SINK_FILE exists ("host:port"), a phone is
# listening: speech is sent there (tts/remote_sink.py) instead of the Mac speakers.
SINK = RemoteSink.from_env()
# Optional (6.3): while the file named by KOKORO_REF_FILE exists, a copy of every block played on the
# speakers goes to the app's echo gate, stamped with when it reaches the speaker (tts/ref_tee.py).
REF_TEE = RefTee.from_env()

VOICES = {
    "af_heart": "US English, female (default, best quality)",
    "af_bella": "US English, female",
    "af_nicole": "US English, female, soft",
    "am_michael": "US English, male",
    "am_fenrir": "US English, male",
    "bf_emma": "British English, female",
    "bm_george": "British English, male",
}

# ---------------------------------------------------------------- text handling

SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
CLAUSE_SPLIT = re.compile(r"(?<=[,;:—])\s+")

# Chunks are whole sentences (short ones merged) so Kokoro gets full prosodic context.
# The first chunk is kept moderate so audio still starts quickly; later chunks can be longer
# because generation (~4-5x real time) runs far ahead of playback by then.
FIRST_CHUNK_WORDS = 12  # first chunk: first sentence(s) up to this; longer ones split at a clause
CHUNK_GROWTH = 2.0     # a chunk is at most this many times longer than the one before it
MAX_CHUNK_WORDS = 40    # longer sentences are split at clause boundaries (also avoids espeak truncation)
MIN_MERGE_WORDS = 4     # a sentence shorter than this is merged with the next one where possible


def clean_for_speech(text: str) -> str:
    """Turn markdown-ish assistant output into something that sounds natural."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)           # drop code blocks
    text = re.sub(r"`([^`]*)`", r"\1", text)                       # inline code -> plain
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)         # [label](url) -> label
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"^\s*\|?[-:| ]+\|[-:| ]*$", " ", text, flags=re.M)  # table separator rows
    text = text.replace("|", ", ")
    text = re.sub(r"^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+", "", text, flags=re.M)  # headings, quotes, bullets
    text = re.sub(r"[*_~]{1,3}", "", text)                         # bold / italic / strike
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lines = [ln if re.search(r"[.!?:;]$", ln) else ln + "." for ln in lines]
    return re.sub(r"\s+", " ", " ".join(lines)).strip()



def _nw(s: str) -> int:
    return len(s.split())


def _split_words(piece: str, limit: int):
    """Last resort for a clause with no punctuation: split into near-equal word runs."""
    words = piece.split()
    n = -(-len(words) // limit)
    size = -(-len(words) // n) if n else limit
    for i in range(0, len(words), size):
        yield " ".join(words[i:i + size])


def _split_long(sentence: str, limit: int):
    """Split a sentence longer than `limit` words at clause boundaries (greedy, clauses merged)."""
    if _nw(sentence) <= limit:
        yield sentence
        return
    buf = ""
    for c in CLAUSE_SPLIT.split(sentence):
        if buf and _nw(buf) + _nw(c) > limit:
            yield from _split_words(buf, limit)
            buf = c
        else:
            buf = (buf + " " + c).strip()
    if buf:
        yield from _split_words(buf, limit)


def chunks(text: str):
    """Yield whole-sentence chunks: the first one moderate (fast start), later ones merged up to
    MAX_CHUNK_WORDS. Only sentences longer than the limit are split, at clause boundaries."""
    n_out = 0
    prev = 0  # words in the previous chunk
    buf = ""

    def limit():
        # Each chunk may be at most GROWTH x the previous one, so it is generated while the
        # previous one plays even when the GPU is busy (no underrun between chunks 1 and 2).
        if n_out == 0:
            return FIRST_CHUNK_WORDS
        return min(MAX_CHUNK_WORDS, max(FIRST_CHUNK_WORDS, int(prev * CHUNK_GROWTH)))

    def emit(c):
        nonlocal n_out, prev
        n_out += 1
        prev = _nw(c)
        return c

    for sent in SENT_SPLIT.split(text):
        sent = sent.strip()
        if not sent:
            continue
        if buf and _nw(buf) + _nw(sent) > limit():
            yield emit(buf)
            buf = ""
        while _nw(sent) > limit():  # an over-long sentence: emit clause groups, limit grows each time
            parts = list(_split_long(sent, limit()))
            yield emit(parts[0])
            sent = " ".join(parts[1:])
        buf = (buf + " " + sent).strip()
        if n_out == 0 and _nw(buf) >= MIN_MERGE_WORDS:  # first chunk: don't wait for more text
            yield emit(buf)
            buf = ""
    if buf:
        yield emit(buf)


# ---------------------------------------------------------------- audio shaping

_FADE_N = max(1, int(SR * FADE_MS / 1000))
_FADE_IN = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, _FADE_N))).astype(np.float32)  # raised cosine


def shape_chunk(audio) -> np.ndarray:
    """Mono float32, soft-limited, with a few-ms raised-cosine fade at both ends so chunk joins
    (and any pause/resume around a chunk) never produce a click."""
    a = np.array(audio, dtype=np.float32, copy=True).reshape(-1)
    if not np.all(np.isfinite(a)):
        a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
    over = np.abs(a) > LIMIT_T
    if over.any():  # soft knee: smooth compression above LIMIT_T, never reaches 1.0
        s = np.sign(a[over])
        a[over] = s * (LIMIT_T + (1 - LIMIT_T) * np.tanh((np.abs(a[over]) - LIMIT_T) / (1 - LIMIT_T)))
    n = min(_FADE_N, len(a) // 2)
    if n:
        a[:n] *= _FADE_IN[:n] if n == _FADE_N else np.linspace(0, 1, n, dtype=np.float32)
        a[-n:] *= _FADE_IN[:n][::-1] if n == _FADE_N else np.linspace(1, 0, n, dtype=np.float32)
    return a


# ---------------------------------------------------------------- audio output


@dataclass
class Job:
    text: str
    voice: str
    speed: float
    t_queued: float = field(default_factory=time.perf_counter)
    t_first_audio: float | None = None
    gap_samples: int = 0  # silence inserted mid-job because generation fell behind playback
    underruns: int = 0    # how many times playback had to pause and re-buffer
    done: threading.Event = field(default_factory=threading.Event)


class Player:
    """Real-time output: a sounddevice callback drains a buffer of audio chunks and job markers.

    The callback holds back a job until PREBUFFER_S of its audio is queued (or the whole job is
    generated); after a mid-job underrun it re-buffers the same way. Chunks arrive pre-faded, and
    underruns can only happen at chunk boundaries, so pauses are always click-free."""

    def __init__(self):
        self.buf: collections.deque = collections.deque()
        self.lock = threading.Lock()          # guards the buffer state (taken by the callback)
        self.stream_lock = threading.RLock()  # guards opening/closing the stream (never inside lock)
        self.cur: np.ndarray | None = None
        self.pos = 0
        self.queued = 0        # audio samples in self.buf (not counting self.cur)
        self.pending_ends = 0  # "end" markers in self.buf (a job's generation has finished)
        self.waiting = False   # holding back output until enough audio is buffered
        self.prebuffer = int(PREBUFFER_S * SR)
        self.stream = None
        self.device_id = None        # CoreAudio default output the stream was opened on
        self.pa_device_id = default_output_id()  # default output when PortAudio last scanned devices
        self.active: Job | None = None  # job between its start and end markers
        self.last_sound = time.monotonic()

    def _ready(self) -> bool:
        return self.queued >= self.prebuffer or self.pending_ends > 0

    def _callback(self, outdata, frames, _time, _status):
        out = outdata[:, 0]
        filled = 0
        with self.lock:
            while filled < frames:
                if self.cur is None:
                    if self.waiting:
                        if not self._ready():
                            break
                        self.waiting = False
                    if not self.buf:
                        if self.active is not None:  # underrun mid-job: pause and re-buffer
                            self.active.underruns += 1
                            self.waiting = True
                        break
                    item = self.buf[0]
                    if isinstance(item, tuple):  # ("start" | "end", job)
                        kind, job = item
                        if kind == "start":
                            if not self._ready():  # pre-buffer before the first sample
                                self.waiting = True
                                break
                            job.t_first_audio = time.perf_counter()
                            self.active = job
                        else:
                            self.pending_ends -= 1
                            self.active = None
                            job.done.set()
                        self.buf.popleft()
                        continue
                    self.buf.popleft()
                    self.queued -= len(item)
                    self.cur, self.pos = item, 0
                n = min(frames - filled, len(self.cur) - self.pos)
                out[filled:filled + n] = self.cur[self.pos:self.pos + n]
                filled += n
                self.pos += n
                if self.pos >= len(self.cur):
                    self.cur = None
            if filled:
                self.last_sound = time.monotonic()
            if self.active is not None and filled < frames:
                self.active.gap_samples += frames - filled
        out[filled:] = 0
        if filled and REF_TEE is not None and REF_TEE.on:   # 6.3: what the speakers are about to play
            try:
                lat = float(_time.outputBufferDacTime) - float(_time.currentTime)
                if not (0.0 <= lat < 2.0) or not _time.outputBufferDacTime:
                    lat = LATENCY_S
            except Exception:
                lat = LATENCY_S
            REF_TEE.push(time.monotonic() + lat, out[:filled].copy())
        if outdata.shape[1] > 1:  # stereo device: same signal on every channel
            outdata[:, 1:] = outdata[:, :1]

    # -- stream management (follows the macOS default output device)

    def _open_stream(self):
        import sounddevice as sd

        cur = default_output_id()
        if cur is not None and cur != self.pa_device_id:  # PortAudio's device list is stale
            reinit_portaudio()
            self.pa_device_id = cur
        try:
            ch = 2 if sd.query_devices(kind="output")["max_output_channels"] >= 2 else 1
        except Exception:
            ch = 1
        # Opened at Kokoro's 24 kHz: CoreAudio's AUHAL converts to the device's own rate.
        self.stream = sd.OutputStream(samplerate=SR, channels=ch, dtype="float32",
                                      latency=LATENCY_S, callback=self._callback)
        self.stream.start()
        self.device_id = cur
        log.info("audio out: %s (%s ch, %.0f ms latency)", device_name(cur) or cur, ch,
                 self.stream.latency * 1000)

    def _close_stream(self):
        s, self.stream = self.stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                log.exception("closing audio stream failed")

    def open(self):
        """Make sure a stream is open on the current default output (call before each job)."""
        with self.stream_lock:
            if self.stream is not None:
                self.check_device()
            if self.stream is None:
                self._open_stream()

    def check_device(self):
        """Reopen on the new default output if it changed (or the stream died). Playback state lives
        in the Player, so a mid-utterance switch simply continues on the new device."""
        with self.stream_lock:
            if self.stream is None:
                return
            cur = default_output_id()
            changed = cur is not None and cur != self.device_id
            if changed or not self.stream.active:
                log.info("default output changed: %s -> %s", device_name(self.device_id),
                         device_name(cur))
                self._close_stream()
                reinit_portaudio()  # safe: no stream open in this process now
                self.pa_device_id = cur
                try:
                    self._open_stream()
                except Exception:
                    log.exception("reopening audio stream failed")

    def close_if_idle(self):
        with self.stream_lock:
            if self.stream is not None and self.idle() and time.monotonic() - self.last_sound > IDLE_CLOSE_S:
                self._close_stream()

    # -- buffer

    def push(self, item):
        with self.lock:
            self.buf.append(item)
            if isinstance(item, tuple):
                if item[0] == "end":
                    self.pending_ends += 1
            else:
                self.queued += len(item)

    def idle(self) -> bool:
        with self.lock:
            return self.cur is None and not self.buf

    def clear(self):
        with self.lock:
            for item in self.buf:
                if isinstance(item, tuple):
                    item[1].done.set()
            if self.active is not None:
                self.active.done.set()
            self.buf.clear()
            self.cur = None
            self.active = None
            self.queued = 0
            self.pending_ends = 0
            self.waiting = False


# ---------------------------------------------------------------- speech engine


class Speaker:
    def __init__(self):
        self.jobs: queue.Queue[Job] = queue.Queue()
        self.player = Player()
        self.cancel = threading.Event()
        self.ready = threading.Event()
        self.generating = False
        self.model = None
        self.load_error: Exception | None = None
        self.remote_until = 0.0  # when the phone will have played everything sent to it

    def start(self):
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._device_watcher, daemon=True).start()

    def _device_watcher(self):
        while True:
            time.sleep(DEVICE_POLL_S)
            try:
                self.player.check_device()
            except Exception:
                log.exception("device check failed")

    def _load(self):
        from mlx_audio.tts.utils import load_model

        try:   # 5.1: MLX's buffer cache is unbounded by default; cap it and empty it after each job
            import mlx.core as mx
            mx.set_cache_limit(MLX_CACHE_LIMIT_MB * 2**20)
        except Exception:
            pass
        try:   # 9.2: espeak (misaki's fallback for unknown words) needs a short data path
            import misaki.espeak  # noqa: F401  (sets the bundled path first)
            import espeak_path
            espeak_path.ensure_short()
        except Exception:
            log.exception("espeak data path")
        t = time.perf_counter()
        self.model = load_model(MODEL_ID)
        # warm up the pipeline and default voice so the first real request is fast
        list(self.model.generate(text="ok.", voice=DEFAULT_VOICE, lang_code=DEFAULT_VOICE[0]))
        log.info("Kokoro model ready in %.1fs", time.perf_counter() - t)

    def synth(self, text: str, voice: str, speed: float):
        """Yield shaped audio chunks for `text` (generator thread side of the pipeline)."""
        lang = voice[0]  # "a" = US English, "b" = British English
        for piece in chunks(text):
            if self.cancel.is_set():
                return
            for r in self.model.generate(text=piece, voice=voice, lang_code=lang, speed=speed):
                if self.cancel.is_set():
                    return
                a = shape_chunk(r.audio)
                if len(a):
                    yield a

    def _worker(self):
        try:
            self._load()
        except Exception as e:  # surfaced to the caller via speak()
            self.load_error = e
            log.exception("model load failed")
        self.ready.set()
        if self.load_error:
            return

        while True:
            try:
                job = self.jobs.get(timeout=1.0)
            except queue.Empty:
                self.player.close_if_idle()
                continue
            self.cancel.clear()
            self.generating = True
            remote = SINK is not None and SINK.active()  # item 15: a phone is listening
            try:
                if remote:
                    self._speak_remote(job)
                    continue
                self.player.open()  # also re-targets the current default output device
                self.player.push(("start", job))  # playback waits for the pre-buffer
                for a in self.synth(job.text, job.voice, job.speed):
                    if self.cancel.is_set():
                        break
                    self.player.push(a)
            except Exception:
                log.exception("synthesis failed")
            finally:
                self.generating = False
                _clear_mlx_cache()
                if self.cancel.is_set() or remote:
                    job.done.set()
                else:
                    self.player.push(("end", job))

    def _speak_remote(self, job: Job):
        """Item 15: send the shaped chunks to the phone instead of the speakers, then stay
        "generating" (so STATE_FILE says speaking) until the phone should have played them."""
        for a in self.synth(job.text, job.voice, job.speed):
            if self.cancel.is_set():
                return
            if job.t_first_audio is None:
                job.t_first_audio = time.perf_counter()
            if not SINK.send(a):
                return
            # the phone starts ~0.15 s after the first chunk arrives and plays chunks back to back
            self.remote_until = max(self.remote_until, time.monotonic() + 0.15) + len(a) / SR
        SINK.end()
        while not self.cancel.is_set() and time.monotonic() < self.remote_until:
            time.sleep(0.03)

    def enqueue(self, job: Job, interrupt: bool) -> int:
        """Returns how many items are ahead of this one."""
        if interrupt:
            self.stop()
            ahead = 0
        else:
            ahead = self.jobs.qsize() + (0 if self.player.idle() and not self.generating else 1)
        self.jobs.put(job)
        return ahead

    def stop(self) -> int:
        cleared = 0
        while True:
            try:
                self.jobs.get_nowait().done.set()
                cleared += 1
            except queue.Empty:
                break
        self.cancel.set()
        self.player.clear()
        if SINK is not None:  # item 15: drop what the phone has queued
            self.remote_until = 0.0
            SINK.stop()
        return cleared


def render_to_wav(text: str, path: str, voice: str = DEFAULT_VOICE, speed: float = DEFAULT_SPEED,
                  model=None) -> float:
    """Render text offline through the same chunking + shaping (no audio device). Returns seconds."""
    import soundfile as sf

    sp = Speaker()
    if model is None:
        sp._load()
    else:
        sp.model = model
    audio = list(sp.synth(clean_for_speech(text), voice, speed))
    a = np.concatenate(audio) if audio else np.zeros(0, np.float32)
    sf.write(path, a, SR, subtype="FLOAT")
    return len(a) / SR


speaker = Speaker()


def _state_file_watcher():
    """Keep STATE_FILE present while generating/playing, absent otherwise, and stop speech when
    STOP_FILE appears (checked every 30 ms)."""
    speaking = None
    while True:
        if STOP_FILE and os.path.exists(STOP_FILE):
            try:
                os.remove(STOP_FILE)
            except OSError:
                pass
            speaker.stop()
        if not STATE_FILE:
            time.sleep(0.03)
            continue
        now = speaker.generating or not speaker.player.idle() or not speaker.jobs.empty()
        if now != speaking:
            speaking = now
            try:
                if now:
                    with open(STATE_FILE, "w") as f:
                        f.write(str(os.getpid()))
                elif os.path.exists(STATE_FILE):
                    os.remove(STATE_FILE)
            except OSError:
                log.exception("state file update failed")
        time.sleep(0.03)

# ---------------------------------------------------------------- MCP server


@asynccontextmanager
async def lifespan(_app):
    # The transport already holds its own handle to the real stdout. Point sys.stdout at stderr
    # so print()s inside mlx-audio/misaki can never land on the JSON-RPC wire.
    sys.stdout = sys.stderr
    logging.getLogger("phonemizer").setLevel(logging.ERROR)
    if MUTE:
        speaker.ready.set()
    else:
        speaker.start()  # load + warm up the model in the background while the session starts
    if STATE_FILE or STOP_FILE:
        threading.Thread(target=_state_file_watcher, daemon=True).start()
    try:
        yield
    finally:
        if STATE_FILE and os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)


mcp = MCPServer(
    name="kokoro-tts",
    lifespan=lifespan,
    instructions=(
        "Speaks text aloud on the user's Mac using a local Kokoro TTS model, streaming. "
        "Use `speak` to tell the user, out loud, what you did or what you need from them: "
        "one short conversational sentence, not the full reply. "
        "Don't read code, file paths, tables or long lists aloud. English only."
    ),
)


@mcp.tool()
async def speak(text: str, voice: str | None = None, speed: float | None = None,
                interrupt: bool = False, wait: bool = False) -> str:
    """Speak text aloud on the user's speakers. Audio starts within a fraction of a second and
    streams while the rest is generated. Returns immediately unless wait=true.

    Args:
        text: What to say. Markdown is cleaned up; code blocks are skipped.
        voice: Voice id (see list_voices). Defaults to af_heart.
        speed: 0.5-2.0, default 1.0.
        interrupt: Stop whatever is currently being said and drop the queue before speaking this.
        wait: Block until this text has finished playing.
    """
    spoken = clean_for_speech(text)
    if not spoken:
        return "Nothing to say after removing code/markdown."
    voice = voice or DEFAULT_VOICE
    if voice not in VOICES and not re.fullmatch(r"[ab][fm]_\w+", voice):
        return f"Unknown voice '{voice}'. Use list_voices."
    speed = min(max(speed or DEFAULT_SPEED, 0.5), 2.0)

    if MUTE:
        log.info("muted speak: %s", spoken)
        return f"Speaking {len(spoken.split())} words with {voice} (now)."
    if not speaker.ready.is_set():
        await asyncio.to_thread(speaker.ready.wait, 60)
    if speaker.load_error:
        return f"TTS model failed to load: {speaker.load_error}"

    job = Job(spoken, voice, speed)
    ahead = speaker.enqueue(job, interrupt)
    words = len(spoken.split())
    if wait:
        await asyncio.to_thread(job.done.wait)
        if job.t_first_audio is None:
            return f"Stopped before {voice} started speaking."
        ms = (job.t_first_audio - job.t_queued) * 1000
        gap = job.gap_samples / SR * 1000
        return f"Spoke {words} words with {voice}; first audio after {ms:.0f} ms; gaps {gap:.0f} ms."
    where = "now" if ahead == 0 else f"after {ahead} item(s) ahead of it"
    return f"Speaking {words} words with {voice} ({where})."


@mcp.tool()
def stop() -> str:
    """Stop speaking immediately and clear anything queued."""
    n = speaker.stop()
    return f"Stopped. Cleared {n} queued item(s)."


@mcp.tool()
def list_voices() -> dict[str, str]:
    """List available voice ids and what they sound like."""
    return VOICES


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--render":  # python server.py --render out.wav "text"
        secs = render_to_wav(" ".join(sys.argv[3:]) or sys.stdin.read(), sys.argv[2])
        print(f"wrote {sys.argv[2]} ({secs:.1f} s)", file=sys.stderr)
    else:
        mcp.run("stdio")
