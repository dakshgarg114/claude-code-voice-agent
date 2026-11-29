"""5.1/5.2 soak through the real app engine: the test WAVs are fed in real time (as the phone feeds
audio: `Engine.feed_remote_audio`), so the VAD, live partial transcription every 0.4 s, smart end of
turn and final transcripts all run exactly as in the app. Final transcripts go to the wizard's
utterance hook, so nothing is sent to Claude. Samples this process's phys_footprint over time.

    .venv/bin/python tests/engine_soak.py --minutes 10 [--csv out.csv] [--unload-after 0]

No mic, no speakers (muted TTS), throwaway data dir. Prints a summary line with first/last/max
footprint, the peaks of each half and a fitted slope (MB/min). Exit 1 if the footprint is still growing (second-half peak > first-half peak + 200 MB, or
a fitted slope above 15 MB/min).
"""

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-soak-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np  # noqa: E402

from memory_soak import load_wav, phys_footprint  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--every", type=float, default=20)
    ap.add_argument("--csv")
    ap.add_argument("--max-slope", type=float, default=15.0, help="fitted MB/min allowed over the whole run")
    ap.add_argument("--max-growth", type=float, default=200.0, help="MB the second half's peak may exceed the first's")
    args = ap.parse_args()

    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    (data / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": True, "auto_listen": False, "model": "claude-haiku-5-5",
        "setup_completed": True, "live_transcript": True, "smart_turn": True, "record_voice": False,
        "unload_models_min": 0}))
    from engine import Engine

    counts = {"partial": 0, "final": 0}
    finals = []

    def emit(ev):
        if ev.get("type") == "partial":
            counts["partial"] += 1

    eng = Engine(emit)
    eng.start()
    t = time.time()
    while not eng.models_ready and time.time() - t < 180:
        time.sleep(0.2)
    assert eng.models_ready, "models did not load"

    def hook(text):
        counts["final"] += 1
        finals.append(text)
    eng.utterance_hook = hook

    clips = [load_wav(p) for p in sorted((ROOT / "tests").glob("*.wav"))]
    silence = np.zeros(int(1.5 * 16000), dtype=np.float32)
    stream = np.concatenate(sum([[c, silence] for c in clips], []))
    import mlx.core as mx

    rows = []
    t0 = time.monotonic()
    end = t0 + args.minutes * 60
    next_sample = 0.0
    pos = 0
    chunk = 512
    while time.monotonic() < end:
        if pos + chunk > len(stream):
            pos = 0
        eng.feed_remote_audio(stream[pos:pos + chunk])
        pos += chunk
        time.sleep(chunk / 16000)
        now = time.monotonic() - t0
        if now >= next_sample:
            fp = phys_footprint() / 2**20
            rows.append((now, fp, mx.get_active_memory() / 2**20, mx.get_cache_memory() / 2**20,
                         counts["partial"], counts["final"]))
            print(f"t={now:6.0f}s footprint={fp:7.0f} MB mlx active={rows[-1][2]:5.0f} cache={rows[-1][3]:4.0f} "
                  f"partials={counts['partial']} finals={counts['final']}", flush=True)
            next_sample = now + args.every
    fp = [r[1] for r in rows]
    t_end = rows[-1][0]
    first = [r[1] for r in rows if r[0] < t_end / 2]
    second = [r[1] for r in rows if r[0] >= t_end / 2]
    # the footprint swings by ~0.8 GB with the length of the utterance being transcribed, so compare
    # the peaks of the two halves (a leak makes the second half's peak climb) and fit a line
    ts = np.array([r[0] for r in rows]) / 60
    slope = float(np.polyfit(ts, np.array(fp), 1)[0]) if len(rows) > 2 else 0.0
    growth = max(second) - max(first) if first and second else 0.0
    print(f"SUMMARY engine soak minutes={args.minutes} partials={counts['partial']} finals={counts['final']} "
          f"first={fp[0]:.0f}MB last={fp[-1]:.0f}MB max={max(fp):.0f}MB peak first half={max(first):.0f}MB "
          f"second half={max(second):.0f}MB (growth {growth:+.0f}MB) fitted slope={slope:+.1f}MB/min",
          flush=True)
    print("last transcript:", finals[-1] if finals else None)
    if args.csv:
        with open(args.csv, "w") as f:
            f.write("t_s,footprint_mb,mlx_active_mb,mlx_cache_mb,partials,finals\n")
            for r in rows:
                f.write(",".join(f"{x:.1f}" for x in r) + "\n")
    ok = counts["final"] > 0 and counts["partial"] > 0 and growth <= args.max_growth and slope <= args.max_slope
    print("PASS" if ok else "FAIL", flush=True)
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    main()
