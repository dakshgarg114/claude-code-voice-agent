"""Silent test of the listening pipeline: feeds a WAV file through the VAD + Parakeet as if it came
from the microphone. Nothing is played and the mic is not used.

  .venv/bin/python tests/offline_test.py tests/two_part_question.wav
"""

import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_agent import FRAME, SR, Listener, Transcriber  # noqa: E402


def main(path: str, speaking_between: tuple[float, float] | None = None):
    audio, sr = sf.read(path, dtype="float32")
    if sr != SR:  # simple resample for the test
        x = np.linspace(0, len(audio), int(len(audio) * SR / sr), endpoint=False)
        audio = np.interp(x, np.arange(len(audio)), audio).astype(np.float32)

    t = time.perf_counter()
    stt = Transcriber()
    print(f"Parakeet loaded in {time.perf_counter() - t:.1f}s")

    results = []
    feed_clock = {"t": 0.0}

    def on_utterance(utt):
        t0 = time.perf_counter()
        text = stt.transcribe(utt)
        results.append((feed_clock["t"], len(utt) / SR, text, time.perf_counter() - t0))

    def is_speaking():
        return bool(speaking_between) and speaking_between[0] <= feed_clock["t"] < speaking_between[1]

    lis = Listener(on_utterance, silence_s=1.0, is_speaking=is_speaking)
    import threading
    threading.Thread(target=lis._run, daemon=True).start()
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        feed_clock["t"] = i / SR
        lis.frames.put(audio[i:i + FRAME])
        time.sleep(0.002)  # let the VAD thread keep up
    while not lis.frames.empty():  # wait for the VAD thread to finish the backlog
        time.sleep(0.05)
    time.sleep(1.5)

    print(f"{len(results)} turn(s) detected")
    for at, dur, text, secs in results:
        print(f"  turn ended at {at:.1f}s | {dur:.1f}s of speech | STT {secs*1000:.0f} ms | {text!r}")


if __name__ == "__main__":
    main(sys.argv[1])
