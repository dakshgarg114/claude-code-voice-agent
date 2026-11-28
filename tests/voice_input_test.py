"""Items 16 + 17 without a mic: a WAV is fed to the engine as one utterance.
Checks the vocabulary correction, that the recording is saved next to the transcript, and that
Claude can add a vocabulary entry with its app tool.

  .venv/bin/python tests/voice_input_test.py
"""
import os
import sys
import time
from pathlib import Path

import soundfile as sf

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine_test  # noqa: E402

audio, sr = sf.read(HERE / "two_part_question.wav", dtype="float32")
audio = audio[: int(sr * 6.5)]   # "Hey Claude, what files are in this folder?"


def on_event(eng, ev):
    if ev["type"] == "models_ready" and not getattr(eng, "_fed", False):
        eng._fed = True
        eng.vocab.add("folder", "directory")
        eng._on_utterance(audio)


eng, events = engine_test.run(
    ["Add a speech recognition vocabulary entry so that 'plot code' becomes 'Claude Code', then say done."],
    on_event=on_event, linger=15)
users = [m for m in eng.chat["messages"] if m["role"] == "user" and m.get("via") == "voice"]
print("voice message:", users[0]["text"] if users else None, flush=True)
rel = users[0]["audio"][0] if users and users[0].get("audio") else None
import engine  # noqa: E402
print("recording saved:", rel, (engine.REC_DIR / rel).exists() if rel else False, flush=True)
print("vocab has plot code:", eng.vocab.entries().get("plot code"), flush=True)
print("apply:", eng.vocab.apply("open plot code in this folder"), flush=True)
os._exit(0)
