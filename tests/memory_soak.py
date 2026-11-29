"""5.1 memory soak: run Parakeet STT the way the app does (live partials every 0.4 s on a growing
utterance, a smart-turn check at each pause, then the final transcript) for N minutes, on the
test WAVs, and sample this process's phys_footprint plus MLX's active/cache memory over time.

    .venv/bin/python tests/memory_soak.py --minutes 10 [--raw] [--csv out.csv]

--raw uses parakeet directly with no MLX cache limits (the pre-5.1 behaviour) for a before number.
No mic, no audio output. Prints one line per sample and a summary (first/last/max footprint, and
the slope over the second half in MB/min, which must be ~0 for a plateau).
"""

import argparse
import ctypes
import os
import sys
import time
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "app"))


def phys_footprint(pid: int | None = None) -> int:
    """Bytes of physical footprint (what Activity Monitor / `footprint` call Memory)."""
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")

    class RUsageV2(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(f"f{i}", ctypes.c_uint64) for i in range(30)]

    info = RUsageV2()
    rc = libproc.proc_pid_rusage(int(pid or os.getpid()), 2, ctypes.byref(info))
    if rc != 0:
        return -1
    # rusage_info_v2 field order after uuid: user_time, system_time, pkg_idle_wkups, interrupt_wkups,
    # pageins, wired_size, resident_size, phys_footprint, ...
    return int(info.f7)


def load_wav(path) -> np.ndarray:
    with wave.open(str(path)) as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        idx = np.linspace(0, len(data) - 1, int(len(data) * 16000 / sr))
        data = np.interp(idx, np.arange(len(data)), data).astype(np.float32)
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--raw", action="store_true", help="no 5.1 fixes (before number)")
    ap.add_argument("--csv")
    ap.add_argument("--every", type=float, default=15, help="seconds between samples")
    args = ap.parse_args()

    import mlx.core as mx

    clips = [load_wav(p) for p in sorted((HERE / "tests").glob("*.wav"))]
    audio = np.concatenate(clips + clips[::-1])      # ~40 s to cut utterances of many lengths from
    rng = np.random.default_rng(1)

    if args.raw:
        from parakeet_mlx import from_pretrained
        from parakeet_mlx.audio import get_logmel

        model = from_pretrained("mlx-community/parakeet-tdt-0.6b-v2")
        logmel = getattr(get_logmel, "__wrapped__", get_logmel)

        def transcribe(a):
            mel = logmel(mx.array(a.astype(np.float32)), model.preprocessor_config)
            return model.generate(mel)[0].text.strip()
    else:
        import voice_agent as va
        stt = va.Transcriber()
        transcribe = stt.transcribe

    rows = []
    t0 = time.monotonic()
    next_sample = 0.0
    n = 0
    end = t0 + args.minutes * 60
    while time.monotonic() < end:
        # one utterance: 1-20 s, partials every 0.4 s of audio (6400 samples) as it grows, then final
        length = int(rng.uniform(1.0, 20.0) * 16000)
        start = int(rng.uniform(0, len(audio) - length))
        utt = audio[start:start + length]
        for k in range(6400, len(utt), 6400):
            transcribe(utt[:k])
            n += 1
        text = transcribe(utt)
        n += 1
        now = time.monotonic() - t0
        if now >= next_sample:
            fp = phys_footprint() / 2**20
            rows.append((now, fp, mx.get_active_memory() / 2**20, mx.get_cache_memory() / 2**20, n))
            print(f"t={now:6.0f}s footprint={fp:8.0f} MB active={rows[-1][2]:6.0f} MB "
                  f"cache={rows[-1][3]:6.0f} MB transcriptions={n}  [{text[:40]}]", flush=True)
            next_sample = now + args.every
    fp = [r[1] for r in rows]
    half = [r for r in rows if r[0] >= rows[-1][0] / 2]
    slope = 0.0
    if len(half) >= 2:
        slope = (half[-1][1] - half[0][1]) / max(1e-9, (half[-1][0] - half[0][0]) / 60)
    print(f"SUMMARY mode={'raw' if args.raw else 'fixed'} minutes={args.minutes} transcriptions={n} "
          f"first={fp[0]:.0f}MB last={fp[-1]:.0f}MB max={max(fp):.0f}MB "
          f"second-half slope={slope:+.1f}MB/min", flush=True)
    if args.csv:
        with open(args.csv, "w") as f:
            f.write("t_s,footprint_mb,mlx_active_mb,mlx_cache_mb,transcriptions\n")
            for r in rows:
                f.write(",".join(f"{x:.1f}" for x in r) + "\n")


if __name__ == "__main__":
    main()
