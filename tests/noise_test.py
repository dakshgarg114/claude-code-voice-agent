"""5.3: does noise reduction help? Mixes synthetic background noise into the test WAVs and compares,
with RNNoise on and off: VAD false triggers on noise alone, and the transcripts (word error rate
against the clean transcript). Silent: no mic, no speakers.

    .venv/bin/python tests/noise_test.py [--quick] [--json out.json] [--start-prob 0.5]

Noises (deterministic, seeded): white, pink (1/f), fan (hum + harmonics + low rumble), keyboard
(random clicks over a quiet floor), cafe (pink noise + overlapping reversed speech, a hard case).
"""

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from memory_soak import load_wav  # noqa: E402

SR = 16000


def norm(x):
    return x / (np.sqrt(np.mean(x ** 2)) + 1e-12)


def make_noise(kind: str, n: int, rng, speech=None) -> np.ndarray:
    if kind == "white":
        return norm(rng.standard_normal(n))
    if kind == "pink":
        f = np.fft.rfftfreq(n, 1 / SR)
        spec = (rng.standard_normal(len(f)) + 1j * rng.standard_normal(len(f))) / np.sqrt(np.maximum(f, 20))
        return norm(np.fft.irfft(spec, n))
    if kind == "fan":
        t = np.arange(n) / SR
        hum = sum(np.sin(2 * np.pi * 120 * k * t + rng.uniform(0, 6)) / k for k in range(1, 6))
        f = np.fft.rfftfreq(n, 1 / SR)
        rumble = np.fft.irfft((rng.standard_normal(len(f)) + 1j * rng.standard_normal(len(f)))
                              * (f < 900) * (f > 40), n)
        return norm(0.6 * norm(hum) + norm(rumble) + 0.15 * rng.standard_normal(n))
    if kind == "keyboard":
        x = 0.05 * rng.standard_normal(n)
        for pos in rng.integers(0, n - 400, size=int(n / SR * 7)):   # ~7 key presses a second
            click = rng.standard_normal(240) * np.exp(-np.arange(240) / 40)
            x[pos:pos + 240] += click
        return norm(x)
    if kind == "cafe":
        base = make_noise("pink", n, rng)
        rev = np.zeros(n)
        src = speech[::-1]
        for k in range(3):                        # three overlapping "voices" (reversed, so unintelligible)
            off = int(rng.integers(0, len(src)))
            seg = np.roll(src, off)
            seg = np.resize(seg, n)
            rev += norm(seg) * rng.uniform(0.5, 1.0)
        return norm(base + 0.8 * norm(rev))
    raise ValueError(kind)


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float) -> np.ndarray:
    active = speech[np.abs(speech) > 0.02]
    s_rms = np.sqrt(np.mean(active ** 2)) if len(active) else np.sqrt(np.mean(speech ** 2))
    return (speech + noise * s_rms / 10 ** (snr_db / 20)).astype(np.float32)


def run_listener(audio: np.ndarray, denoise: bool, stt=None, start_prob=None, denoise_stt=False):
    """Feed audio through the real Listener (VAD) as if from the mic; return (speech starts, turns)."""
    import voice_agent as va
    old = va.START_PROB
    if start_prob is not None:
        va.START_PROB = start_prob
    turns, starts = [], [0]
    lis = va.Listener(lambda u: turns.append(u), silence_s=1.0, is_speaking=lambda: False,
                      on_speech_start=lambda: starts.__setitem__(0, starts[0] + 1), denoise=denoise)
    lis.denoise_stt = denoise_stt
    th = threading.Thread(target=lis._run, daemon=True)
    th.start()
    for i in range(0, len(audio) - 512 + 1, 512):
        lis.frames.put(audio[i:i + 512])
    while not lis.frames.empty():
        time.sleep(0.02)
    time.sleep(0.5)
    va.START_PROB = old
    texts = [stt.transcribe(u, release=True) for u in turns] if stt else []
    return starts[0], len(turns), texts


def wer(ref: str, hyp: str) -> float:
    import re
    r = re.findall(r"[a-z0-9']+", ref.lower())
    h = re.findall(r"[a-z0-9']+", hyp.lower())
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--start-prob", type=float, default=None)
    ap.add_argument("--denoise-stt", action="store_true", help="STT also gets the denoised audio")
    args = ap.parse_args()
    import voice_agent as va
    stt = va.Transcriber()
    rng = np.random.default_rng(5)
    clips = [load_wav(p) for p in sorted((ROOT / "tests").glob("*.wav"))]
    pad = np.zeros(int(1.5 * SR), dtype=np.float32)
    speech = np.concatenate([pad] + sum([[c, pad] for c in clips], []))
    _, _, clean = run_listener(speech, False, stt)
    ref = " ".join(clean)
    print(f"clean reference ({len(clean)} turns): {ref}", flush=True)
    kinds = ["white", "pink", "fan", "keyboard", "cafe"]
    snrs = [10, 0] if not args.quick else [5]
    rows = []
    for kind in kinds:
        for snr in snrs:
            noise = make_noise(kind, len(speech), rng, speech=speech)
            noisy = mix(speech, noise, snr)
            noise_only = make_noise(kind, 20 * SR, rng, speech=speech)
            # noise-only level = what the same noise would be at this SNR against this speech
            s_rms = np.sqrt(np.mean(speech[np.abs(speech) > 0.02] ** 2))
            noise_only = (norm(noise_only) * s_rms / 10 ** (snr / 20)).astype(np.float32)
            row = {"noise": kind, "snr_db": snr}
            for dn in (False, True):
                st, ft, _ = run_listener(noise_only, dn, None, args.start_prob)
                _, nt, texts = run_listener(noisy, dn, stt, args.start_prob, args.denoise_stt)
                hyp = " ".join(texts)
                key = "on" if dn else "off"
                row[key] = {"false_starts_20s": st, "false_turns_20s": ft, "turns": nt,
                            "wer": round(wer(ref, hyp), 3), "text": hyp}
            rows.append(row)
            print(f"{kind:8s} {snr:3d} dB | off: false starts {row['off']['false_starts_20s']:2d} turns "
                  f"{row['off']['false_turns_20s']:2d} WER {row['off']['wer']:.2f} | on: false starts "
                  f"{row['on']['false_starts_20s']:2d} turns {row['on']['false_turns_20s']:2d} WER "
                  f"{row['on']['wer']:.2f}", flush=True)
    tot = {k: {"false_turns": sum(r[k]["false_turns_20s"] for r in rows),
               "false_starts": sum(r[k]["false_starts_20s"] for r in rows),
               "mean_wer": round(float(np.mean([r[k]["wer"] for r in rows])), 3)} for k in ("off", "on")}
    print("TOTAL", json.dumps(tot), flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps({"reference": ref, "rows": rows, "total": tot}, indent=1))
    os._exit(0)


if __name__ == "__main__":
    main()
