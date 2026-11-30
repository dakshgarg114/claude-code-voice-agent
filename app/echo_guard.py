"""6.3: barge-in that ignores CVA's own voice on the Mac speakers.

Why it was needed: on the built-in speakers the mic hears Claude's voice. Apple's voice-processing
echo canceller (4.9, app/aec.py) often can't start on macOS (error -10875 when the mic and speaker
devices or channel layouts differ), and the old fallback, a level gate, learned the "echo level"
during the TTS pre-buffer (the speaking flag goes up ~0.5 s before any sound), then never let the
real echo raise it. So Claude's own voice counted as the user talking over it.

What this does instead: the app knows exactly what is being played and when. The TTS server sends
a copy of every block it hands to the speakers, stamped with the time it reaches the speaker
(tts/server.py RefTee -> RefReceiver here); the voice-processing player tees its audio the same way
(TeePlayer). EchoReference keeps that as a power envelope. EchoGate learns the echo path from it
(delay and gain, continuously, kept across replies) and predicts how loud Claude's echo is in each
mic frame, including the room's reverb tail. A mic frame only counts as the user when it is
confidently speech AND clearly louder (6 dB) than the predicted echo; barge-in needs that for most
of ~0.45 s. Then, if speech recognition is loaded, a quick transcript confirms it: no real words, or
words that are just what CVA is saying, means echo (and the gate learns from it).

Without a reference (an old TTS server, a recording playing in the UI) the level gate is used, fixed:
it only learns from audible echo, every frame counts, and the floor is kept between replies.

Everything here is numpy only and has no audio I/O, so tests/echo_test.py runs it on synthetic echo.
"""

import collections
import difflib
import re
import socket
import struct
import sys
import threading
import time

import numpy as np

BIN_S = 0.008                 # reference envelope resolution
FRAME_S = 512 / 16000         # one VAD frame
DELAYS = np.arange(-0.04, 0.44 + 1e-9, BIN_S)   # echo delay search: timestamp error + room + mic latency
DEFAULT_DELAY = 0.06
DEFAULT_GAIN = 20.0           # before the first calibration: assume a very loud echo (no barge-in yet)
TAIL_DECAY = 0.45             # reverb: predicted echo power decays by this factor per frame (~-3.5 dB / 32 ms)
MARGIN = 1.25                 # user frame: mic power > MARGIN x predicted echo, where the prediction
                              # already uses the 98th percentile echo gain (so ~4-5 dB above typical echo)
NOISE_MARGIN = 3.0            # ...and > NOISE_MARGIN x the background noise
MIN_RMS = 0.01                # ...and at least this loud
USER_PROB = 0.85              # ...and the VAD is this confident
VOTE_FRAMES = 14              # barge-in: of the last 14 frames (~0.45 s)...
VOTE_NEED = 5                 # ...at least 5 (~0.16 s) are the user (then the transcript check)
CONFIRM_S = 0.7               # audio sent to the quick transcript check
CALIB_MIN_S = 1.0             # reference-active audio needed before the first calibration
CALIB_EVERY_S = 0.5
HISTORY_S = 8.0
GAIN_QUANTILE = 0.98
CALIB_MIN_FRAMES = 25         # frames with audible reference needed to calibrate (~0.8 s)
LEVEL_RATIO = 2.5             # fallback level gate (no reference)
LEVEL_WINDOW_S = 3.0
LEVEL_WARMUP_S = 1.2
NBANDS = 12                   # 6.3 multi-band check: mic vs predicted echo per frequency band
BAND_EDGES = np.geomspace(150.0, 7500.0, NBANDS + 1)
BAND_MARGIN = 2.0             # a band is "the user" when its power > 2x the band's predicted echo...
BAND_NEED = 3                 # ...and a frame is the user when at least 3 bands are
FFT_N = 1024
STOP_WORDS = {"stop", "wait", "hold", "pause", "cancel", "quiet", "enough", "hey", "no"}
FILLERS = {"um", "uh", "hmm", "mm", "mhm", "ah", "oh", "er", "erm", "eh"}


def log(msg: str):
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- what is being played


class EchoReference:
    """Power envelope of the audio being played, on a fixed 8 ms grid of monotonic time, plus the
    recent texts CVA is speaking. Thread-safe: sources add from their threads, the Listener reads."""

    PCM_SR = 16000
    PCM_BIN = int(BIN_S * 16000)          # 128 samples of 16 kHz audio per bin

    def __init__(self, keep_s: float = 30.0):
        self.cap = int(keep_s / BIN_S)
        self.key = np.full(self.cap, -1, dtype=np.int64)
        self.esum = np.zeros(self.cap)
        self.cnt = np.zeros(self.cap)
        self.pcm = np.zeros((self.cap, self.PCM_BIN), dtype=np.float32)   # the audio itself (16 kHz)
        self.lock = threading.Lock()
        self.texts = collections.deque(maxlen=12)    # (time, text)
        self.until = 0.0            # when the last known audio finishes playing
        self.sources = 0            # connected reference sources (TTS tee, vpio player)
        self.alive = False          # tests / callers may force "a reference is available"
        self.untracked = False      # something else is playing (a recording in the UI): no reference
        self.blocks = 0

    # sources
    def add(self, t0: float, pcm, sr: float):
        a = np.asarray(pcm, dtype=np.float64).reshape(-1)
        if not len(a):
            return
        k = np.floor((t0 + np.arange(len(a)) / sr) / BIN_S).astype(np.int64)
        uniq, inv = np.unique(k, return_inverse=True)
        es = np.bincount(inv, weights=a * a)
        cs = np.bincount(inv).astype(np.float64)
        slots = uniq % self.cap
        # the audio at 16 kHz (for the transcript check: what was CVA saying at that moment?)
        n16 = int(len(a) * self.PCM_SR / sr)
        s16 = int(round(t0 * self.PCM_SR)) + np.arange(n16, dtype=np.int64)
        a16 = np.interp(np.arange(n16) * sr / self.PCM_SR, np.arange(len(a)), a).astype(np.float32)
        k16, off16 = s16 // self.PCM_BIN, s16 % self.PCM_BIN
        with self.lock:
            stale = self.key[slots] != uniq
            self.esum[slots[stale]] = 0.0
            self.cnt[slots[stale]] = 0.0
            self.pcm[slots[stale]] = 0.0
            self.key[slots] = uniq
            self.esum[slots] += es
            self.cnt[slots] += cs
            ok = self.key[k16 % self.cap] == k16
            self.pcm[k16[ok] % self.cap, off16[ok]] = a16[ok]
            self.until = max(self.until, t0 + len(a) / sr)
            self.blocks += 1

    def stop(self, t: float):
        """Audio scheduled to play at or after t was dropped (interrupt): forget it."""
        kt = int(np.floor(t / BIN_S))
        with self.lock:
            self.key[self.key >= kt] = -1
            self.until = min(self.until, t)

    def add_text(self, text: str, t: float | None = None):
        if text and text.strip():
            self.texts.append((time.monotonic() if t is None else t, text))

    # readers
    @property
    def available(self) -> bool:
        return (self.alive or self.sources > 0) and not self.untracked

    def bins(self, k0: int, k1: int) -> np.ndarray:
        ks = np.arange(k0, k1, dtype=np.int64)
        slots = ks % self.cap
        with self.lock:
            valid = (self.key[slots] == ks) & (self.cnt[slots] > 0)
            return np.where(valid, self.esum[slots] / np.maximum(self.cnt[slots], 1), 0.0)

    def audio(self, t0: float, t1: float) -> np.ndarray:
        """The played audio (16 kHz) between t0 and t1; silence where nothing was played."""
        k0, k1 = int(np.floor(t0 / BIN_S)), int(np.floor(t1 / BIN_S)) + 1
        ks = np.arange(k0, k1, dtype=np.int64)
        slots = ks % self.cap
        with self.lock:
            valid = self.key[slots] == ks
            rows = np.where(valid[:, None], self.pcm[slots], 0.0).astype(np.float32)
        return rows.reshape(-1)

    def audio_until(self) -> float:
        return self.until

    def recent_text(self, now: float, window_s: float = 120.0) -> str:
        return " ".join(t for (ts, t) in list(self.texts) if now - ts <= window_s)


# ---------------------------------------------------------------- the gate


def _cummean(p: np.ndarray):
    c = np.concatenate([[0.0], np.cumsum(p)])
    return c


_FREQS = np.fft.rfftfreq(FFT_N, 1 / 16000)
_BAND_IDX = [np.where((_FREQS >= lo) & (_FREQS < hi))[0] for lo, hi in zip(BAND_EDGES[:-1], BAND_EDGES[1:])]


def band_powers(x) -> np.ndarray:
    """Power spectral density of 16 kHz audio averaged in NBANDS log-spaced bands (length-independent)."""
    x = np.asarray(x, dtype=np.float64).reshape(-1)[-FFT_N:]
    if len(x) < 64:
        return np.zeros(NBANDS)
    w = np.hanning(len(x))
    X = np.abs(np.fft.rfft(x * w, FFT_N)) ** 2 / np.sum(w * w)
    return np.array([X[i].mean() for i in _BAND_IDX])


class EchoGate:
    """Per mic frame: is this the user, or CVA's own echo? See the module docstring."""

    def __init__(self, ref: EchoReference, frame_s: float = FRAME_S):
        self.ref = ref
        self.frame_s = frame_s
        self.gain = None            # echo power / reference power (None = not calibrated yet)
        self.delay = DEFAULT_DELAY
        self.corr = 0.0
        self.hist = collections.deque(maxlen=int(HISTORY_S / frame_s))   # (t_end, mic_power)
        self.held = []              # frames of a barge-in candidate, kept out of calibration
        self.since_calib = 0
        self.noise_hist = collections.deque(maxlen=int(10 / frame_s))
        self.noise = 1e-7
        self.tail = 0.0
        self.last_t = None
        self.bgain = None           # per-band echo gains (None until calibrated)
        self.btail = np.zeros(NBANDS)
        self.bnoise_hist = collections.deque(maxlen=int(10 / frame_s))
        self.bnoise = np.full(NBANDS, 1e-12)
        # fallback level gate
        self.level_hist = collections.deque(maxlen=int(LEVEL_WINDOW_S / frame_s))
        self.level_floor = 0.0
        self.mode = "ref"
        self.last = {}

    # ---- helpers
    def _ref_window(self, t_end: np.ndarray, delay: float) -> np.ndarray:
        """Mean reference power over each frame window shifted by delay (widened by a bin each side)."""
        lo = t_end - self.frame_s - delay - BIN_S
        hi = t_end - delay + BIN_S
        k0 = int(np.floor(lo.min() / BIN_S))
        k1 = int(np.floor(hi.max() / BIN_S)) + 1
        c = _cummean(self.ref.bins(k0, k1))
        a = np.clip(np.floor(lo / BIN_S).astype(np.int64) - k0, 0, k1 - k0)
        b = np.clip(np.floor(hi / BIN_S).astype(np.int64) - k0 + 1, 0, k1 - k0)
        return (c[b] - c[a]) / np.maximum(b - a, 1)

    @staticmethod
    def _with_tail(r: np.ndarray, t: np.ndarray, frame_s: float) -> np.ndarray:
        out = np.empty_like(r)
        prev, pt = 0.0, None
        for i in range(len(r)):
            if pt is not None and t[i] - pt > 2.5 * frame_s:
                prev = 0.0                       # a gap (another reply): no tail across it
            prev = max(r[i], prev * TAIL_DECAY)
            out[i] = prev
            pt = t[i]
        return out

    def _ref_bands(self, t_end: float, delay: float) -> np.ndarray:
        return band_powers(self.ref.audio(t_end - self.frame_s - delay - BIN_S, t_end - delay + BIN_S))

    def _calibrate_bands(self, t, mb):
        rb = np.array([self._ref_bands(x, self.delay) for x in t])
        out = np.empty_like(rb)                 # reverb tail, per band
        prev, pt = np.zeros(NBANDS), None
        for i in range(len(t)):
            if pt is not None and t[i] - pt > 2.5 * self.frame_s:
                prev = np.zeros(NBANDS)
            prev = np.maximum(rb[i], prev * TAIL_DECAY)
            out[i] = prev
            pt = t[i]
        g = np.full(NBANDS, np.nan)
        for b in range(NBANDS):
            r = out[:, b]
            sig = r > max(r.max() * 0.01, 1e-14)
            if sig.sum() >= 15:
                g[b] = np.quantile(np.maximum(mb[sig, b] - self.bnoise[b], 0) / r[sig], GAIN_QUANTILE)
        if np.isnan(g).all():
            return
        g[np.isnan(g)] = np.nanmax(g)
        self.bgain = np.maximum(g, 1e-6)

    def calibrate(self):
        if len(self.hist) < int(CALIB_MIN_S / self.frame_s):
            return
        hl = list(self.hist)
        t = np.array([x[0] for x in hl])
        m = np.maximum(np.array([x[1] for x in hl]) - self.noise, 0.0)
        mb = np.array([x[2] for x in hl])
        best = None
        for d in DELAYS:
            e = self._with_tail(self._ref_window(t, d), t, self.frame_s)
            sig = e > max(e.max() * 0.02, 1e-10)
            if sig.sum() < CALIB_MIN_FRAMES:
                continue
            x, y = np.sqrt(e[sig]), np.sqrt(m[sig])
            if x.std() < 1e-9 or y.std() < 1e-9:
                continue
            c = float(np.corrcoef(x, y)[0, 1])
            if best is None or c > best[0]:
                best = (c, d, e, sig)
        if best is None:
            return
        c, d, e, sig = best
        strong = sig & (e >= np.median(e[sig]) * 0.5)
        if strong.sum() < 8:
            return
        g = float(np.quantile(m[strong] / e[strong], GAIN_QUANTILE))
        self.since_calib = 0
        if c < 0.3:
            return                  # no clear echo path yet: keep what we had (or the cautious default)
        self.corr = c
        self.delay = float(d)
        self.gain = max(g, 1e-6)
        self._calibrate_bands(t, mb)

    def predicted_echo(self, t_end: float) -> float:
        if self.gain is None:     # not calibrated: the loudest reference anywhere in the delay range
            k0 = int(np.floor((t_end - self.frame_s - DELAYS[-1]) / BIN_S))
            k1 = int(np.floor((t_end - DELAYS[0]) / BIN_S)) + 1
            r = float(self.ref.bins(k0, k1).max())
        else:
            r = float(self._ref_window(np.array([t_end]), self.delay)[0])
        if self.last_t is not None and t_end - self.last_t > 2.5 * self.frame_s:
            self.tail = 0.0
            self.btail[:] = 0.0
        self.tail = max(r, self.tail * TAIL_DECAY)
        self.last_t = t_end
        return (self.gain if self.gain is not None else DEFAULT_GAIN) * self.tail

    # ---- the per-frame decision (called only while CVA is speaking, plus the echo tail)
    def user_frame(self, t_end: float, frame, prob: float) -> bool:
        """frame: the raw mic samples (16 kHz) of this VAD frame, captured ending at t_end."""
        frame = np.asarray(frame, dtype=np.float64)
        power = float(np.mean(frame ** 2))
        if not self.ref.available:
            self.mode = "level"
            return self._level_frame(power, prob)
        self.mode = "ref"
        echo = self.predicted_echo(t_end)
        mb = band_powers(frame)
        basic = prob >= USER_PROB and power >= MIN_RMS ** 2
        nb = None
        if self.bgain is not None:
            rb = self._ref_bands(t_end, self.delay)
            self.btail = np.maximum(rb, self.btail * TAIL_DECAY)
            nb = int(np.sum(mb > BAND_MARGIN * self.bgain * self.btail + NOISE_MARGIN * self.bnoise))
            user = basic and nb >= BAND_NEED and power > 0.5 * echo
        else:
            user = basic and power > MARGIN * echo + NOISE_MARGIN * self.noise
        if user:
            self.held.append((t_end, power, mb))
            if len(self.held) > 4 * VOTE_FRAMES:          # a long run that never became a barge-in
                self.held = self.held[VOTE_FRAMES:]
        else:
            if echo < 1e-12:
                self.quiet_frame(frame)            # nothing of CVA's in the room right now: background noise
            if self.held and len(self.held) > VOTE_FRAMES:
                self.held = self.held[-VOTE_FRAMES:]
            self.hist.append((t_end, power, mb))
            self.since_calib += 1
            if self.since_calib >= int(CALIB_EVERY_S / self.frame_s) and not self.held:
                self.calibrate()
        self.last = {"echo": echo, "power": power, "prob": prob, "user": user, "bands": nb}
        return user

    def quiet_frame(self, frame):
        """A frame while CVA is silent: tracks the background noise (broadband and per band)."""
        frame = np.asarray(frame, dtype=np.float64)
        self.noise_hist.append(float(np.mean(frame ** 2)))
        self.bnoise_hist.append(band_powers(frame))
        if len(self.noise_hist) >= 10:
            self.noise = max(float(np.quantile(np.array(self.noise_hist), 0.2)), 1e-9)
            self.bnoise = np.maximum(np.quantile(np.array(self.bnoise_hist), 0.2, axis=0), 1e-14)

    def drop_candidate(self):
        """A few user-like frames that never became a candidate: neither echo nor user evidence."""
        self.held = []

    def candidate_done(self, confirmed: bool):
        """A barge-in candidate was confirmed (the user: keep it out of calibration) or rejected
        (it was echo: learn from it, so the gate gets stricter)."""
        if not confirmed:
            if self.mode == "level":
                self.level_hist.extend(float(np.sqrt(h[1])) for h in self.held)
            else:
                self.hist.extend(self.held)
                self.calibrate()
        self.held = []

    def turn_end(self):
        self.held = []
        self.tail = 0.0

    # ---- fallback: level gate (no reference)
    def _level_frame(self, power: float, prob: float) -> bool:
        """Only audible frames teach the floor (the old gate learned the pre-buffer silence), the floor
        is kept between replies, and a candidate's frames go back in if it wasn't a barge-in."""
        rms = float(np.sqrt(power))
        if len(self.level_hist) >= int(LEVEL_WARMUP_S / self.frame_s):
            self.level_floor = max(self.level_floor * 0.995, float(np.percentile(self.level_hist, 90)))
        user = (self.level_floor > 0 and prob >= USER_PROB
                and rms > max(self.level_floor * LEVEL_RATIO, MIN_RMS))
        if user:
            self.held.append((0.0, power, None))
            if len(self.held) > 4 * VOTE_FRAMES:
                self.held = self.held[VOTE_FRAMES:]
        elif power > NOISE_MARGIN * self.noise:
            self.level_hist.append(rms)
        self.last = {"echo": self.level_floor ** 2, "power": power, "prob": prob, "user": user}
        return user


# ---------------------------------------------------------------- transcript check


_WORD = re.compile(r"[a-z0-9']+")


def words(text: str) -> list:
    return _WORD.findall((text or "").lower().replace("’", "'"))


def is_echo_transcript(heard: str, spoken: str) -> bool:
    """True when the quick transcript is CVA's own speech: no real words, or (nearly) all the words
    heard are words CVA is saying. Interruption words ("stop", "wait", ...) heard alone are the user."""
    h = [w for w in words(heard) if (len(w) > 1 or w in ("i", "a")) and w not in FILLERS]
    if not h:
        return True
    s = set(words(spoken))
    if not s:
        return False
    if len(h) <= 3 and any(w in STOP_WORDS and w not in s for w in h):
        return False

    def known(w):
        return w in s or any(difflib.SequenceMatcher(None, w, x).ratio() >= 0.75 for x in s if abs(len(x) - len(w)) <= 3)
    match = sum(1 for w in h if known(w))
    return match / len(h) >= 0.6


def confirm_with_reference(transcribe, audio, t0: float, t1: float, ref: EchoReference, delay: float,
                           now: float | None = None) -> tuple[bool, str, str]:
    """6.3: is the barge-in candidate (mic audio between t0 and t1) the user? Transcribes it and the
    audio CVA was playing at that moment (shifted by the echo delay, with some slack), and compares the
    words. Without played audio in that window, the recent spoken text is used instead.
    Returns (is_user, heard, spoken)."""
    heard = transcribe(audio)
    played = ref.audio(t0 - delay - 0.6, t1 - delay + 0.25)
    if len(played) and float(np.sqrt(np.mean(played.astype(np.float64) ** 2))) > 1e-3:
        spoken = transcribe(played)
    else:
        spoken = "" if ref.available else ref.recent_text(time.monotonic() if now is None else now)
    return (not is_echo_transcript(heard, spoken)), heard, spoken


# ---------------------------------------------------------------- reference sources


REF_HEADER = struct.Struct("<dI")       # play time (time.monotonic of the first sample), byte count
REF_STOP = 0                            # byte count 0: audio from `play time` on was dropped
REF_SR = 24000


class RefReceiver:
    """127.0.0.1 TCP listener for the TTS server's reference tee (tts/server.py RefTee). Frames:
    REF_HEADER then float32 mono 24 kHz PCM; a zero byte count = stop (drop audio from that time)."""

    def __init__(self, ref: EchoReference):
        self.ref = ref
        self.port = None
        self._sock = None

    def start(self) -> int:
        if self.port:
            return self.port
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(4)
        self._sock, self.port = s, s.getsockname()[1]
        threading.Thread(target=self._accept, args=(s,), daemon=True, name="echo-ref").start()
        return self.port

    def _accept(self, s):
        while True:
            try:
                conn, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        self.ref.sources += 1
        try:
            with conn:
                while True:
                    head = _recv_exact(conn, REF_HEADER.size)
                    if head is None:
                        return
                    t, n = REF_HEADER.unpack(head)
                    if n == REF_STOP:
                        self.ref.stop(t)
                        continue
                    if n > 8 * 1024 * 1024:
                        return
                    body = _recv_exact(conn, n)
                    if body is None:
                        return
                    self.ref.add(t, np.frombuffer(body[: n // 4 * 4], dtype="<f4"), REF_SR)
        except OSError:
            return
        finally:
            self.ref.sources = max(0, self.ref.sources - 1)

    def close(self):
        s, self._sock, self.port = self._sock, None, None
        if s:
            try:
                s.close()
            except OSError:
                pass


def _recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class TeePlayer:
    """Wraps a player fed by aec.PlaybackSink (the voice-processing engine): everything it plays is
    also added to the reference, scheduled back to back after the current audio."""

    def __init__(self, player, ref: EchoReference, sr: float = REF_SR, latency: float = 0.03):
        self.player, self.ref, self.sr, self.latency = player, ref, sr, latency
        self.t_end = 0.0
        ref.sources += 1

    def play(self, pcm):
        now = time.monotonic()
        t0 = max(now + self.latency, self.t_end)
        self.t_end = t0 + len(pcm) / self.sr
        self.ref.add(t0, pcm, self.sr)
        self.player.play(pcm)

    def stop(self):
        self.ref.stop(time.monotonic())
        self.t_end = 0.0
        self.player.stop()

    def __getattr__(self, name):          # end() and anything else go to the real player
        return getattr(self.player, name)

    def close(self):
        self.ref.sources = max(0, self.ref.sources - 1)
