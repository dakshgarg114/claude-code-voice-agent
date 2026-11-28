"""Phase 3 without a mic: WAVs are fed through the real Listener (Silero VAD) and Parakeet.

  .venv/bin/python tests/listener_test.py

1. live transcription: partial transcripts arrive while "speaking"            (item 5)
2. smart end of turn: a pause after an unfinished phrase waits ~3 s            (item 20)
3. barge-in: Claude's echo (quiet) doesn't trigger, the user's voice does      (item 7)
"""
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
import soundfile as sf

os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
import voice_agent as va  # noqa: E402
from turn_end import TurnEndPolicy  # noqa: E402

stt = va.Transcriber()


def load(name):
    a, sr = sf.read(ROOT / "tests" / name, dtype="float32")
    if a.ndim > 1:
        a = a.mean(axis=1)
    if sr != va.SR:
        x = np.linspace(0, len(a), int(len(a) * va.SR / sr), endpoint=False)
        a = np.interp(x, np.arange(len(a)), a).astype(np.float32)
    return a


def feed(lis, audio, realtime=False):
    lis.stream = object()          # pretend the mic is open (nothing is opened)
    t = threading.Thread(target=lis._run, daemon=True)
    t.start()
    for i in range(0, len(audio) - va.FRAME + 1, va.FRAME):
        lis.frames.put(audio[i:i + va.FRAME])
        time.sleep(va.FRAME_S if realtime else 0.002)
    while not lis.frames.empty():
        time.sleep(0.05)
    time.sleep(1.0)


# 1 + 2 -------------------------------------------------------------------
speech = load("two_part_question.wav")
silence = np.zeros(int(va.SR * 2), dtype=np.float32)   # 2 s pause: > 1 s normal, < 3 s smart
for smart in (False, True):
    turns, partials, pauses = [], [], []

    def needed(audio):
        text = stt.transcribe(audio)
        secs = TurnEndPolicy(1.0, smart=True).needed_silence(text)
        pauses.append((text, secs))
        return secs

    lis = va.Listener(lambda a: turns.append(stt.transcribe(a)), 1.0, lambda: False,
                      on_speech_start=lambda: None,
                      on_partial=(lambda a: partials.append(len(a))) if not smart else None,
                      needed_silence=needed if smart else None)
    # cut the second question after "And can you", then a 2 s pause
    cut = int(va.SR * 5.1)
    feed(lis, np.concatenate([speech[:cut], silence]))
    if not smart:
        print(f"live: {len(partials)} partial callbacks; turns: {turns}")
    else:
        print(f"smart: pauses checked {pauses}; turns: {turns}")

# 3 -------------------------------------------------------------------------
voice = load("short_pause.wav")
speaking = {"on": True}
barged = []
lis = va.Listener(lambda a: None, 1.0, lambda: speaking["on"], on_speech_start=lambda: None,
                  barge_in=True, on_barge_in=lambda: barged.append(time.monotonic()))
echo = voice * 0.15                  # Claude's voice coming back through the mic, quieter
feed(lis, echo)
print(f"barge-in during echo only: {len(barged)} (want 0)")
lis2 = va.Listener(lambda a: None, 1.0, lambda: speaking["on"], on_speech_start=lambda: None,
                   barge_in=True, on_barge_in=lambda: barged.append(time.monotonic()))
n = int(va.SR * 2)
mix = np.concatenate([echo[:n], echo[n:2 * n] + voice[:n]])   # user starts talking over it
feed(lis2, mix)
print(f"barge-in when the user talks over it: {len(barged)} (want >= 1)")
sys.stdout.flush()
os._exit(0)
