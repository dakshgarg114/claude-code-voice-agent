"""Objective TTS playback-quality check, with no speakers and no audio device.

Runs long multi-sentence texts through the real pipeline: the server's own chunking, real Kokoro
generation in the server's worker thread, and the server's real Player callback. Instead of a sound
card, a simulated device thread pulls fixed-size blocks from the callback at the real playback rate.
Each block must be delivered within the stream's output latency; if the callback runs late (for
example because the generator thread holds the GIL), the device plays silence, exactly like an
xrun on CoreAudio. Underruns inside the Player (generation falling behind) also show up as silence.

Measured per text:
  gap ms        silence inserted inside a job (Player underruns + device xruns)
  gaps          number of separate silent holes inside speech (>= 1 ms of exact zeros)
  disc          discontinuities: jumps > 0.05 into/out of those holes, plus hard chunk joins
  clip          samples with |x| >= 0.999
  first ms      time from speak() to first sample leaving the device (callback time + latency)

Output WAVs go to build/tts_quality/ (git-ignored).

  # before/after (old = tts/server.py at git HEAD, extracted to build/old_server.py)
  HF_HUB_OFFLINE=1 <python> tests/tts_quality.py --impl both
  # same, with a GPU/CPU load thread running (stands in for STT running at the same time)
  HF_HUB_OFFLINE=1 <python> tests/tts_quality.py --impl both --contention
  # CoreAudio default-device read + device-follow logic (fake stream, opens no audio)
  <python> tests/tts_quality.py --device-check
<python> = .venv/bin/python, or /Users/daksh/Desktop/Research/MCP/TTS/.venv/bin/python.
"""

import argparse
import importlib.util
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "tts_quality"
SR = 24000
BLOCK = 256           # frames per device callback (~10.7 ms at 24 kHz, a typical CoreAudio IO size)
OLD_LATENCY = 0.0244  # what latency="low" gives on this Mac (sd default_low_output_latency)

TEXTS = [
    # typical assistant reply
    "I looked through the build logs and found the problem. The test runner was picking up an old "
    "copy of the configuration file from the cache directory, so every run used the previous settings. "
    "I cleared the cache, pinned the path in the setup script, and added a check that fails loudly if "
    "the file is missing. All forty two tests pass now, and the whole suite takes about ninety seconds. "
    "Do you want me to commit this, or would you like to look at the diff first?",
    # long sentences, few full stops
    "Although the original design assumed that every request would arrive in order, the logs from last "
    "night show that the mobile client retries aggressively when the network drops, which means the "
    "server sometimes sees the same message two or three times, occasionally out of order, and the "
    "deduplication step only compares the last identifier it saw rather than keeping a short window of "
    "recent ones; the fix is to keep a small set of recent identifiers per session, expire them after a "
    "minute, and reject anything already in the set, which costs almost nothing in memory.",
    # short sentences, rapid fire
    "Done. The server is up. It listens on port eight thousand. Logs go to the usual place. "
    "Memory looks fine. CPU is quiet. I also renamed the old folder. Nothing else changed. "
    "One warning remains. It is harmless. I can silence it later. Anything else?",
    # mixed: numbers, questions, clauses
    "Here is the summary for this week. Revenue was up about twelve percent, mostly from the new annual "
    "plans, while churn stayed flat at just under three percent. Support tickets dropped by a fifth after "
    "the onboarding change, but the average reply time went up slightly, from four hours to almost five. "
    "Two things need a decision from you: whether to extend the trial to thirty days, and whether we "
    "should hire another support person before the holidays. What do you think?",
]


def load_impl(name: str):
    """Import tts/server.py (new) or its git HEAD version (old) as a fresh module."""
    if name == "old":
        path = ROOT / "build" / "old_server.py"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            src = subprocess.run(["git", "show", "HEAD:tts/server.py"], cwd=ROOT, check=True,
                                 capture_output=True, text=True).stdout
            path.write_text(src)
    else:
        path = ROOT / "tts" / "server.py"
    sys.path.insert(0, str(ROOT / "tts"))
    spec = importlib.util.spec_from_file_location(f"kokoro_server_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SimDevice(threading.Thread):
    """Pulls BLOCK frames from the Player callback at the real playback rate. A callback that
    returns later than `latency` after its block was requested leaves the device starved: that
    time is recorded as silence (an xrun)."""

    def __init__(self, player, latency: float):
        super().__init__(daemon=True)
        self.player, self.latency = player, latency
        self.rec: list[np.ndarray] = []
        self.xrun_samples = 0
        self.xruns = 0
        self.halt = threading.Event()

    def run(self):
        out = np.zeros((BLOCK, 1), np.float32)
        t0, k = time.perf_counter(), 0
        while not self.halt.is_set():
            due = t0 + k * BLOCK / SR
            d = due - time.perf_counter()
            if d > 0:
                time.sleep(d)
            in_job = self.player.active is not None
            out[:] = 0
            self.player._callback(out, BLOCK, None, None)
            late = time.perf_counter() - (due + self.latency)
            if late > 0:
                n = int(late * SR)
                self.rec.append(np.zeros(n, np.float32))
                if in_job or self.player.active is not None:
                    self.xruns += 1
                    self.xrun_samples += n
                t0 += late
            self.rec.append(out[:, 0].copy())
            k += 1


def contention(stop: threading.Event):
    """Background GPU + Python load, roughly like Parakeet transcribing in the same machine."""
    import mlx.core as mx

    a = mx.random.normal((1536, 1536))
    while not stop.is_set():
        for _ in range(4):
            a = mx.tanh(a @ a * 1e-3)
        mx.eval(a)
        s = 0
        for i in range(20000):  # pure-Python work that holds the GIL
            s += i * i
        time.sleep(0.002)


def analyse(audio: np.ndarray, pushed: list[np.ndarray]) -> tuple[int, int]:
    """Returns (silent holes inside speech, discontinuities)."""
    nz = np.flatnonzero(audio != 0)
    if not len(nz):
        return 0, 0
    a = audio[nz[0]:nz[-1] + 1]
    z = (a == 0).astype(np.int8)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], z, [0]])))
    starts, ends = edges[::2], edges[1::2]
    holes = disc = 0
    for s, e in zip(starts, ends):
        if e - s < SR // 1000:
            continue
        holes += 1
        disc += int(abs(a[s - 1]) > 0.05) + int(e < len(a) and abs(a[e]) > 0.05)
    for p, q in zip(pushed, pushed[1:]):  # hard joins between consecutive chunks
        if len(p) and len(q) and abs(float(p[-1]) - float(q[0])) > 0.05:
            disc += 1
    return holes, disc


def run_impl(name: str, model, voice: str, with_load: bool):
    mod = load_impl(name)
    sp = mod.Speaker()
    sp.model = model
    sp._load = lambda: None  # model is shared and already warm
    pl = sp.player
    for meth in ("open", "close_if_idle", "check_device"):  # never touch a real audio device
        if hasattr(pl, meth):
            setattr(pl, meth, lambda *a, **k: None)
    pushed: list[np.ndarray] = []
    real_push = pl.push

    def push(item):
        if not isinstance(item, tuple):
            pushed.append(item)
        real_push(item)

    pl.push = push
    threading.Thread(target=sp._worker, daemon=True).start()
    sp.ready.wait()
    latency = getattr(mod, "LATENCY_S", OLD_LATENCY)
    tag = name + ("_load" if with_load else "")
    rows = []
    for i, text in enumerate(TEXTS):
        pushed.clear()
        dev = SimDevice(pl, latency)
        stop_load = threading.Event()
        if with_load:
            threading.Thread(target=contention, args=(stop_load,), daemon=True).start()
        dev.start()
        time.sleep(0.2)
        job = mod.Job(mod.clean_for_speech(text), voice, 1.0)
        sp.enqueue(job, interrupt=False)
        job.done.wait(300)
        time.sleep(latency + 0.05)
        dev.halt.set()
        dev.join()
        stop_load.set()
        audio = np.concatenate(dev.rec)
        import soundfile as sf

        OUT.mkdir(parents=True, exist_ok=True)
        sf.write(OUT / f"{tag}_{i + 1}.wav", audio, SR, subtype="FLOAT")
        holes, disc = analyse(audio, pushed)
        rows.append(dict(
            text=i + 1, impl=tag, chunks=len(pushed),
            secs=sum(len(p) for p in pushed) / SR,
            gap_ms=(job.gap_samples + dev.xrun_samples) / SR * 1000,
            underrun_ms=job.gap_samples / SR * 1000, xrun_ms=dev.xrun_samples / SR * 1000,
            holes=holes, disc=disc, clip=int(np.sum(np.abs(audio) >= 0.999)),
            first_ms=((job.t_first_audio - job.t_queued) + latency) * 1000 if job.t_first_audio else float("nan"),
        ))
        r = rows[-1]
        print(f"    first chunk: {next(iter(mod.chunks(mod.clean_for_speech(text))))!r}")
        print(f"  {tag:9s} text {r['text']}: {r['secs']:5.1f}s audio, {r['chunks']:2d} chunks, "
              f"gap {r['gap_ms']:7.1f} ms (underrun {r['underrun_ms']:.0f}, xrun {r['xrun_ms']:.0f}), "
              f"holes {r['holes']:3d}, disc {r['disc']:3d}, clip {r['clip']}, first {r['first_ms']:.0f} ms",
              flush=True)
    sp.stop()
    return rows


def device_check():
    """Reads the CoreAudio default device IDs and exercises the Player's device-follow logic with a
    fake stream (no audio device is opened, PortAudio is not touched)."""
    sys.path.insert(0, str(ROOT))
    from tts.coreaudio import default_input_id, default_output_id, device_name

    o, i = default_output_id(), default_input_id()
    print(f"default output: {o} ({device_name(o)}); default input: {i} ({device_name(i)})")
    assert isinstance(o, int) and isinstance(i, int), "could not read CoreAudio default devices"

    mod = load_impl("new")
    events = []

    class FakeStream:
        active = True

        def stop(self):
            events.append("stop")

        def close(self):
            events.append("close")

    pl = mod.Player()
    fake_id = {"v": 100}
    mod.default_output_id = lambda: fake_id["v"]
    mod.reinit_portaudio = lambda: events.append("reinit")

    def fake_open():
        events.append(f"open@{fake_id['v']}")
        pl.stream, pl.device_id = FakeStream(), fake_id["v"]

    pl._open_stream = fake_open
    pl.open()
    pl.check_device()                       # unchanged: nothing happens
    assert events == ["open@100"], events
    fake_id["v"] = 200                      # user picks AirPods mid-utterance
    pl.push(np.ones(1000, np.float32))
    pl.check_device()
    assert events == ["open@100", "stop", "close", "reinit", "open@200"], events
    assert pl.queued == 1000                # buffered speech survives the switch
    print("device follow logic OK:", events)


def main():
    if "--device-check" in sys.argv:
        return device_check()
    ap = argparse.ArgumentParser()
    ap.add_argument("--impl", choices=["old", "new", "both"], default="both")
    ap.add_argument("--contention", action="store_true", help="also run with a GPU/CPU load thread")
    ap.add_argument("--load-only", action="store_true", help="only run with the load thread")
    ap.add_argument("--texts", default="1,2,3,4", help="which texts to run, e.g. 2,3")
    ap.add_argument("--voice", default="af_heart")
    args = ap.parse_args()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.pop("KOKORO_MUTE", None)

    import warnings
    warnings.filterwarnings("ignore")
    from mlx_audio.tts.utils import load_model

    sys.stdout.flush()
    model = load_model("mlx-community/Kokoro-82M-bf16")
    list(model.generate(text="Warm up, please.", voice=args.voice, lang_code=args.voice[0]))

    impls = ["old", "new"] if args.impl == "both" else [args.impl]
    loads = [True] if args.load_only else [False, True] if args.contention else [False]
    global TEXTS
    TEXTS = [TEXTS[int(i) - 1] for i in args.texts.split(",")]
    rows = []
    for with_load in loads:
        for name in impls:
            rows += run_impl(name, model, args.voice, with_load)

    print("\n| impl | text | audio s | chunks | gap ms | holes | disc | clipped | first audio ms |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['impl']} | {r['text']} | {r['secs']:.1f} | {r['chunks']} | {r['gap_ms']:.0f} | "
              f"{r['holes']} | {r['disc']} | {r['clip']} | {r['first_ms']:.0f} |")
    print(f"\nWAVs in {OUT}")


if __name__ == "__main__":
    main()
