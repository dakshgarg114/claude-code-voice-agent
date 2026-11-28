"""Kokoro TTS MCP server: lets Claude Code speak text aloud on this Mac, streaming.

Tools:
  speak(text, voice?, speed?, interrupt?, wait?)  queue text to be spoken
  stop()                                          stop speaking and clear the queue
  list_voices()                                   available voices

Streaming design:
  generator thread  -> splits text into small chunks, synthesises each one, pushes audio to a buffer
  audio callback    -> pulls from that buffer in real time and plays it
Playback starts as soon as the first chunk exists and generation keeps running ahead of playback,
so there is no wait for the whole text and no gap between sentences.

English only. Run by Claude Code over stdio. Env: KOKORO_VOICE, KOKORO_SPEED.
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

MODEL_ID = "mlx-community/Kokoro-82M-bf16"
SR = 24000
DEFAULT_VOICE = os.environ.get("KOKORO_VOICE", "af_heart")
DEFAULT_SPEED = float(os.environ.get("KOKORO_SPEED", "1.0"))
IDLE_CLOSE_S = 5.0  # close the audio device after this much silence (picks up device changes, e.g. AirPods)
# Optional: a file that exists exactly while speech is being generated or played. A voice agent
# can watch it to ignore its microphone while the assistant talks (prevents hearing itself).
STATE_FILE = os.environ.get("KOKORO_STATE_FILE")
# Optional: KOKORO_MUTE=1 accepts speak() calls but plays nothing (for silent testing).
MUTE = os.environ.get("KOKORO_MUTE") == "1"
# Optional: another process (e.g. the voice-agent app) creates this file to stop speech at once.
STOP_FILE = os.environ.get("KOKORO_STOP_FILE")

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

FIRST_CHUNK_WORDS = 10  # keep the very first chunk short so audio starts fast
MAX_CHUNK_WORDS = 30    # longer pieces are split at clause boundaries (also avoids espeak truncation)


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


def _split_words(piece: str, limit: int):
    words = piece.split()
    for i in range(0, len(words), limit):
        yield " ".join(words[i:i + limit])


def _split_piece(piece: str, first: bool):
    """Break a piece into chunks: short first chunk, nothing longer than MAX_CHUNK_WORDS."""
    limit = FIRST_CHUNK_WORDS if first else MAX_CHUNK_WORDS
    if len(piece.split()) <= limit:
        yield piece
        return
    clauses = CLAUSE_SPLIT.split(piece)
    if first:
        head = clauses[0]
        if len(head.split()) > limit:  # no early comma: cut the head at a word boundary
            head_words = head.split()
            yield " ".join(head_words[:limit])
            rest = " ".join(head_words[limit:] + [" ".join(clauses[1:])]).strip()
        else:
            yield head
            rest = " ".join(clauses[1:]).strip()
        if rest:
            yield from _split_piece(rest, first=False)
        return
    buf = ""
    for c in clauses:
        if buf and len((buf + " " + c).split()) > limit:
            yield from _split_words(buf, limit)
            buf = c
        else:
            buf = (buf + " " + c).strip()
    if buf:
        yield from _split_words(buf, limit)


def chunks(text: str):
    """Yield small chunks of text, sentence by sentence, with a short first chunk."""
    first = True
    for sent in SENT_SPLIT.split(text):
        if not sent.strip():
            continue
        for c in _split_piece(sent.strip(), first):
            first = False
            yield c


# ---------------------------------------------------------------- audio output


@dataclass
class Job:
    text: str
    voice: str
    speed: float
    t_queued: float = field(default_factory=time.perf_counter)
    t_first_audio: float | None = None
    gap_samples: int = 0  # silence inserted mid-job because generation fell behind playback
    done: threading.Event = field(default_factory=threading.Event)


class Player:
    """Real-time output: a sounddevice callback drains a buffer of audio chunks and job markers."""

    def __init__(self):
        self.buf: collections.deque = collections.deque()
        self.lock = threading.Lock()
        self.cur: np.ndarray | None = None
        self.pos = 0
        self.stream = None
        self.active: Job | None = None  # job between its start and end markers
        self.last_sound = time.monotonic()

    def _callback(self, outdata, frames, _time, _status):
        out = outdata[:, 0]
        filled = 0
        with self.lock:
            while filled < frames:
                if self.cur is None:
                    if not self.buf:
                        break
                    item = self.buf.popleft()
                    if isinstance(item, tuple):  # ("start" | "end", job)
                        kind, job = item
                        if kind == "start":
                            job.t_first_audio = time.perf_counter()
                            self.active = job
                        else:
                            self.active = None
                            job.done.set()
                        continue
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

    def open(self):
        if self.stream is None:
            import sounddevice as sd

            self.stream = sd.OutputStream(samplerate=SR, channels=1, dtype="float32",
                                          latency="low", callback=self._callback)
            self.stream.start()

    def close_if_idle(self):
        if self.stream is not None and self.idle() and time.monotonic() - self.last_sound > IDLE_CLOSE_S:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def push(self, item):
        with self.lock:
            self.buf.append(item)

    def idle(self) -> bool:
        with self.lock:
            return self.cur is None and not self.buf

    def clear(self):
        with self.lock:
            for item in self.buf:
                if isinstance(item, tuple):
                    item[1].done.set()
            self.buf.clear()
            self.cur = None
            self.active = None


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

    def start(self):
        threading.Thread(target=self._worker, daemon=True).start()

    def _load(self):
        from mlx_audio.tts.utils import load_model

        t = time.perf_counter()
        self.model = load_model(MODEL_ID)
        # warm up the pipeline and default voice so the first real request is fast
        list(self.model.generate(text="ok.", voice=DEFAULT_VOICE, lang_code=DEFAULT_VOICE[0]))
        log.info("Kokoro model ready in %.1fs", time.perf_counter() - t)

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
            try:
                self.player.open()
                started = False
                lang = job.voice[0]  # "a" = US English, "b" = British English
                for piece in chunks(job.text):
                    if self.cancel.is_set():
                        break
                    for r in self.model.generate(text=piece, voice=job.voice,
                                                 lang_code=lang, speed=job.speed):
                        if self.cancel.is_set():
                            break
                        if not started:  # marks the moment the first sample reaches the speaker
                            self.player.push(("start", job))
                            started = True
                        self.player.push(np.asarray(r.audio, dtype=np.float32).reshape(-1))
            except Exception:
                log.exception("synthesis failed")
            finally:
                self.generating = False
                if self.cancel.is_set():
                    job.done.set()
                else:
                    self.player.push(("end", job))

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
        return cleared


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
        return f"Speaking {len(spoken.split())} words with {voice} (muted)."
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
    mcp.run("stdio")
