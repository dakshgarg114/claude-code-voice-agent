"""6.3: barge-in vs CVA's own voice on speakers, offline with synthetic echo. No mic, no audio out.

  .venv/bin/python tests/echo_test.py            # full run (real Silero VAD; Parakeet for the transcript check)
  .venv/bin/python tests/echo_test.py --quick    # fewer scenarios, no Parakeet (CI-friendly)

The echo is CVA's TTS output (tests/audio/cva_speech_*.wav, rendered by make_echo_fixtures.py) through a
simulated laptop speaker and room: no bass, a presence peak, soft clipping, a direct path plus early
reflections and a reverb tail (RT60 0.25-0.6 s), at quiet / normal / loud volumes, with background
noise, and with the playback timestamps off by -20 to +300 ms. The speaking flag goes up 0.6 s before
the first sound (the TTS pre-buffer), which is what fooled the old gate.

Checks:
- echo only: zero barge-ins in every scenario, with the reference gate, with and without the
  transcript check (and the old level gate, re-simulated, is shown for comparison);
- echo + a user interruption ("Stop. What's the time?" etc., one in CVA's own voice): every one is
  detected, and how fast;
- no reference available (fallback level gate): no false triggers on the same echo, user still detected
  when clearly louder;
- unit checks of EchoReference, the transcript matcher and the gate's calibration.
"""
import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

os.environ.setdefault("HF_HUB_OFFLINE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
import voice_agent as va  # noqa: E402
import echo_guard as eg  # noqa: E402

QUICK = "--quick" in sys.argv
ONLY = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--only=")), None)   # run matching scenarios
SR = 16000
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{("  " + str(detail)[:500]) if detail is not None and str(detail) != "" else ""}", flush=True)


def load(name):
    a, sr = sf.read(ROOT / "tests" / "audio" / f"{name}.wav", dtype="float32")
    assert sr == SR
    return a


def rms(x):
    return float(np.sqrt(np.mean(np.asarray(x, np.float64) ** 2)))


# ---------------------------------------------------------------- simulated speaker + room

def speaker_room(x, rng, rt60=0.4, drive=1.5, direct_ms=3.0):
    """Laptop speaker (high-pass ~300 Hz, peak ~3 kHz, roll-off above 7 kHz, soft clipping) into a room."""
    n = len(x)
    nfft = 1 << int(np.ceil(np.log2(n + SR)))
    f = np.fft.rfftfreq(nfft, 1 / SR)
    hp = (f / 300.0) ** 4 / (1 + (f / 300.0) ** 4)
    peak = 1 + 1.5 * np.exp(-((f - 3000) / 900.0) ** 2)
    lp = 1 / (1 + (f / 7000.0) ** 6)
    y = np.fft.irfft(np.fft.rfft(x, nfft) * hp * peak * lp, nfft)[:n]
    y = np.tanh(drive * y / max(np.max(np.abs(y)), 1e-6)) / np.tanh(drive)       # speaker distortion
    # room impulse response: direct path, a few early reflections, exponential noise tail
    L = int(SR * rt60 * 1.2)
    h = np.zeros(L)
    h[int(direct_ms * SR / 1000)] = 1.0
    for ms, g in ((7, 0.5), (13, 0.35), (21, 0.3), (34, 0.2)):
        h[int(ms * SR / 1000)] += g * rng.choice([-1, 1])
    t = np.arange(L) / SR
    h += 0.15 * rng.standard_normal(L) * np.exp(-6.9 * t / rt60) * (t > 0.01)
    y = np.fft.irfft(np.fft.rfft(y, nfft) * np.fft.rfft(h, nfft), nfft)[:n]
    return y.astype(np.float32)


def pink(n, rng):
    w = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(w)) + 1.0
    return np.fft.irfft(w / np.sqrt(f), n).astype(np.float32)


# ---------------------------------------------------------------- one scenario through the real Listener

class Scenario:
    def __init__(self, name, speech, echo_rms, ts_err, rt60, seed, user=None, user_at=None, user_rms=0.06,
                 noise_rms=0.002, ref=True, confirm=None, prebuffer=0.6):
        self.__dict__.update(locals())


def run(sc, transcriber=None, denoise=False):
    if ONLY and ONLY not in sc.name:
        return [], None, None, {"skipped": True, "rejected": 0, "mode": "ref" if sc.ref else "level"}, (None, np.zeros(0, np.float32), 0, 0)
    rng = np.random.default_rng(sc.seed)
    play = load(sc.speech)
    lead = 1.5                                   # the mic hears only the room before CVA speaks
    t0 = 100.0                                   # simulated monotonic time when "speaking" goes up
    audio_start = t0 + sc.prebuffer              # first sample at the speaker
    total = sc.prebuffer + len(play) / SR + 1.5
    n = int(total * SR)
    nlead = int(lead * SR)
    mic = np.zeros(n, np.float32)
    echo = speaker_room(play, rng, rt60=sc.rt60)
    echo *= sc.echo_rms / max(rms(echo[np.abs(echo) > 1e-4]), 1e-9)
    i0 = max(0, int((sc.prebuffer + sc.ts_err) * SR))     # the echo arrives ts_err after the reported time
    seg = echo[: max(0, min(len(echo), n - i0))]
    mic[i0:i0 + len(seg)] += seg
    noise = pink(n, rng)
    mic += noise * (sc.noise_rms / max(rms(noise), 1e-9))
    user_t = None
    if sc.user:
        u = load(sc.user)
        u = u * (sc.user_rms / max(rms(u[np.abs(u) > 1e-3]), 1e-9))
        ui = int((sc.prebuffer + sc.user_at) * SR)
        mic[ui:ui + len(u)] += u[: n - ui]
        # the first voiced sample of the user's audio
        on = np.argmax(np.abs(u) > 0.01)
        user_t = t0 + sc.prebuffer + sc.user_at + on / SR

    ref = eg.EchoReference()
    speech_end = audio_start + len(play) / SR
    if sc.ref:
        ref.alive = True
        ref.add_text(TEXTS[sc.speech], t0)
        # the tee reports blocks as they go to the device (in 2048-sample blocks, like the player callback)
        for j in range(0, len(play), 2048):
            ref.add(audio_start + j / SR, play[j:j + 2048], SR)
    barges = []
    lis = va.Listener(lambda a: None, 1.0, lambda: t0 <= lis.now_t < speech_end, on_speech_start=lambda: None,
                      barge_in=True, on_barge_in=lambda: barges.append(lis.now_t), echo_ref=ref,
                      denoise=denoise)
    checks = []
    if sc.confirm and transcriber is not None:
        def confirm(a, ta, tb, delay):
            user, heard, spoken = eg.confirm_with_reference(transcriber.transcribe, a, ta, tb, ref, delay, now=lis.now_t)
            checks.append((round(ta - t0, 2), heard, spoken[:60], user))
            return user
        lis.confirm_barge = confirm
    if not sc.ref:
        ref.alive = False
    lis.stream = object()
    noise0 = pink(nlead, rng)
    noise0 *= sc.noise_rms / max(rms(noise0), 1e-9)
    for j in range(0, nlead - 512 + 1, 512):
        lis.process(noise0[j:j + 512], t0 - lead + (j + 512) / SR)
    for j in range(0, n - 512 + 1, 512):
        lis.process(mic[j:j + 512], t0 + (j + 512) / SR)
    gate = lis._echo_gate
    info = {"barges": [round(b - t0, 2) for b in barges], "rejected": lis.barge_rejected,
            "gain": None if gate is None or gate.gain is None else round(float(gate.gain), 4),
            "delay": None if gate is None else round(gate.delay, 3), "corr": None if gate is None else round(gate.corr, 2),
            "mode": None if gate is None else gate.mode, "checks": checks}
    latency = None
    if user_t is not None and barges:
        after = [b for b in barges if b >= user_t - 0.05]
        if after:
            latency = after[0] - user_t
    return barges, user_t, latency, info, (lis, mic, t0, speech_end)


def old_gate_false_triggers(lis_mic, t0, speech_end):
    """The round-4/5 level gate, re-simulated on the same mic signal (for the report)."""
    import vad_np                    # 9.2: the app's numpy Silero VAD (same outputs as the torch model)
    vad = vad_np.load_silero_vad()
    import collections
    echo_levels = collections.deque(maxlen=int(va.ECHO_WINDOW_S / va.FRAME_S))
    warmup = int(va.ECHO_WARMUP_S / va.FRAME_S)
    run_, n_barge, floor = 0, 0, 0.0
    import denoise as dn
    den = dn.Denoiser() if dn.available() else None      # 5.3: the VAD saw denoised audio
    x = lis_mic[: int((speech_end + va.ECHO_GUARD_S - t0) * SR)]
    if den is not None:
        x = np.concatenate([den.process(x[j:j + 512]) for j in range(0, len(x), 512)])
    for j in range(0, len(x) - 512 + 1, 512):
        fr = x[j:j + 512].astype(np.float32)
        prob = vad(fr.copy(), SR)
        r = rms(fr)
        ready = len(echo_levels) >= warmup
        if ready:
            floor = float(np.percentile(echo_levels, 90))
        loud = ready and r > max(floor * va.BARGE_RATIO, va.BARGE_MIN_RMS)
        if not (prob >= va.BARGE_PROB and loud):
            echo_levels.append(r)
        run_ = run_ + 1 if (prob >= va.BARGE_PROB and loud) else 0
        if run_ >= int(va.BARGE_S / va.FRAME_S):
            run_ = 0
            n_barge += 1
            echo_levels.clear()       # the old code began a new utterance here; count and carry on
    return n_barge


TEXTS = {}


def unit_tests():
    ref = eg.EchoReference()
    x = np.ones(1600, np.float32) * 0.1
    ref.add(10.0, x, 16000)                      # 0.1 s of power 0.01 from t=10
    p = ref.bins(int(10.0 / eg.BIN_S), int(10.1 / eg.BIN_S))
    check("6.3 reference: power envelope on the 8 ms grid", np.allclose(p, 0.01, atol=1e-6) and len(p) == 12, p[:3])
    check("6.3 reference: plays until", abs(ref.audio_until() - 10.1) < 1e-6)
    ref.stop(10.05)
    p = ref.bins(int(10.0 / eg.BIN_S), int(10.1 / eg.BIN_S))
    check("6.3 reference: stop drops audio scheduled after the stop", p[:6].min() > 0 and p[-5:].max() == 0, p)
    check("6.3 reference: an untracked sound makes it unavailable",
          (lambda r: (setattr(r, "alive", True), setattr(r, "untracked", True), not r.available)[-1])(eg.EchoReference()))
    # the TTS server's tee -> the app's receiver, over real localhost TCP
    import tempfile
    sys.path.insert(0, str(ROOT / "tts"))
    from ref_tee import RefTee
    ref = eg.EchoReference()
    rx = eg.RefReceiver(ref)
    port = rx.start()
    f = Path(tempfile.mkdtemp()) / "ref"
    tee = RefTee(str(f), start=False)
    tee.step(0.0)
    check("6.3 tee: off while the app hasn't written the ref file", not tee.on and tee.sock is None)
    f.write_text(f"127.0.0.1:{port}")
    tee._next_check = 0.0
    tee.step()
    deadline = time.time() + 3
    while ref.sources == 0 and time.time() < deadline:
        time.sleep(0.02)
    check("6.3 tee: connects as soon as the file appears (the gate knows a reference exists)", tee.on and ref.sources == 1 and ref.available)
    tee.push(50.0, np.full(2400, 0.2, np.float32))
    tee.step()
    deadline = time.time() + 3
    while ref.blocks == 0 and time.time() < deadline:
        time.sleep(0.02)
    p = ref.bins(int(50.0 / eg.BIN_S), int(50.1 / eg.BIN_S))
    check("6.3 tee: played audio arrives with its play time", ref.blocks == 1 and np.allclose(p, 0.04, atol=1e-5), p[:3])
    tee.stop(50.05)
    tee.step()
    time.sleep(0.2)
    check("6.3 tee: a stop drops what hadn't played yet", ref.bins(int(50.06 / eg.BIN_S), int(50.1 / eg.BIN_S)).max() == 0)
    f.unlink()
    tee._next_check = 0.0
    tee.step()
    time.sleep(0.2)
    check("6.3 tee: off again when the file goes away", not tee.on and ref.sources == 0)
    rx.close()

    class FakePlayer:
        def __init__(self):
            self.played, self.stopped, self.ended = [], 0, 0
        def play(self, a): self.played.append(len(a))
        def stop(self): self.stopped += 1
        def end(self): self.ended += 1
    ref = eg.EchoReference()
    fp = FakePlayer()
    tp = eg.TeePlayer(fp, ref)
    tp.play(np.full(2400, 0.1, np.float32))
    tp.play(np.full(2400, 0.1, np.float32))
    tp.end()
    until = ref.audio_until() - time.monotonic()
    check("6.3 vpio tee: the voice-processing player's audio goes into the reference, back to back",
          fp.played == [2400, 2400] and fp.ended == 1 and 0.15 < until < 0.3 and ref.sources == 1, (fp.played, until))
    tp.stop()
    check("6.3 vpio tee: stop drops the queued reference", fp.stopped == 1 and ref.audio_until() <= time.monotonic() + 0.01)

    spoken = "Sure. Here's a short story. The lighthouse keeper climbed the spiral stairs every evening."
    cases = [("", True), ("the lighthouse keeper climbed", True), ("lighthouse keepers climbed the stairs", True),
             ("stop what's the time", False), ("wait", False), ("hold on", False),
             ("actually can you open my calendar instead", False), ("um", True), ("evening", True),
             ("hey never mind that tell me a joke", False)]
    bad = [(h, want) for h, want in cases if eg.is_echo_transcript(h, spoken) != want]
    check("6.3 transcript check: echo vs the user's own words", not bad, bad)
    check("6.3 transcript check: 'stop' said by CVA itself is echo", eg.is_echo_transcript("stop here", "Should I stop here, or wait?"))


def main():
    t_start = time.time()
    for k in ("cva_speech_1", "cva_speech_2"):
        TEXTS[k] = {
            "cva_speech_1": "Sure. Here's a short story. The lighthouse keeper climbed the spiral stairs every evening, counting all one hundred and twelve steps. At the top, he polished the great lens until it shone, then lit the lamp and watched the beam sweep across the dark water. Most nights were quiet, but on the night of the storm, a small fishing boat appeared, fighting the waves. He signalled with the lamp, and slowly, carefully, the boat found its way into the harbour.",
            "cva_speech_2": "I checked your calendar. You have three meetings tomorrow: the design review at ten, lunch with Sam at half past twelve, and a planning call at four. Should I stop here, or do you want me to wait and read the notes for each one?",
        }[k]
    unit_tests()
    if "--unit" in sys.argv:          # CI: the reference, tee, TCP link and transcript matcher only (no models)
        bad = [r for r in RESULTS if not r[1]]
        print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed (unit)", flush=True)
        sys.exit(1 if bad else 0)
    import denoise as dn
    use_dn = dn.available()
    transcriber = None
    if not QUICK:
        print("loading Parakeet for the transcript check…", flush=True)
        transcriber = va.Transcriber()

    # ---- echo only
    vols = [0.015, 0.04, 0.08] if not QUICK else [0.04, 0.08]
    errs = [-0.02, 0.05, 0.15, 0.3] if not QUICK else [0.05, 0.3]
    rts = [0.15, 0.6] if not QUICK else [0.15]
    speeches = ["cva_speech_1", "cva_speech_2"] if not QUICK else ["cva_speech_2"]
    confirms = [False, True] if transcriber else [False]
    false_new, false_old, total, rejected = 0, 0, 0, 0
    worst = []
    seed = 0
    old_done = set()
    for sp in speeches:
        for v in vols:
            for e in errs:
                for rt in rts:
                    for cf in confirms:
                        seed += 1
                        sc = Scenario(f"{sp} vol{v} err{e} rt{rt} confirm{cf}", sp, v, e, rt, seed, confirm=cf)
                        barges, _, _, info, (lis, mic, t0, end) = run(sc, transcriber, denoise=use_dn)
                        if info.get("skipped"):
                            continue
                        total += 1
                        rejected += info["rejected"]
                        if barges:
                            false_new += len(barges)
                            worst.append((sc.name, info))
                        key = (sp, v, e, rt)
                        if key not in old_done and not cf:
                            old_done.add(key)
                            false_old += old_gate_false_triggers(mic, t0, end)
    print(f"echo only: {total} runs; new gate false barge-ins: {false_new}; transcript rejections: {rejected}; "
          f"old level gate (same audio): {false_old} false barge-ins in {len(old_done)} runs", flush=True)
    check("6.3 echo only: zero false barge-ins with the reference gate", false_new == 0, worst[:4])
    if old_done:
        check("6.3 the old gate is shown to false-trigger on the same echo (the bug reproduced)", false_old > 0, false_old)

    # ---- echo + user interruptions
    # The user speaks at a normal level (rms 0.06) and, over loud speakers, at least ~2 dB above CVA's echo
    # (people raise their voice to talk over loud audio). The quiet-user-over-loud-speakers case is run
    # too and reported separately (not pass/fail): the echo is louder than the user there.
    users = ["user_stop", "user_wait", "user_calendar", "user_joke"]
    lat, missed, hard = [], [], []
    seed = 1000
    for sp in speeches:
        for v in ([0.015, 0.04, 0.08] if not QUICK else [0.04]):
            for i, u in enumerate(users):
                for cf in confirms:
                    for quiet in ([False, True] if v >= 0.08 else [False]):
                        seed += 1
                        at = [3.1, 5.7, 8.3, 10.9][i] if sp == "cva_speech_2" else [4.2, 9.5, 15.1, 20.6][i]
                        urms = 0.06 if quiet else max(0.06, 1.25 * v)
                        sc = Scenario(f"{sp} vol{v} {u} confirm{cf}{' quietuser' if quiet else ''}", sp, v, 0.08, 0.4, seed,
                                      user=u, user_at=at, user_rms=urms, confirm=cf)
                        barges, ut, latency, info, _ = run(sc, transcriber, denoise=use_dn)
                        if info.get("skipped"):
                            continue
                        early = [b for b in barges if b + 100.0 < ut - 0.05]
                        if quiet:
                            hard.append(latency is not None and not early)
                        elif latency is None or early:
                            missed.append((sc.name, info, round(ut - 100.0, 2)))
                        else:
                            lat.append(latency)
    print(f"interruptions: {len(lat)} detected, {len(missed)} missed; latency median "
          f"{np.median(lat) if lat else float('nan'):.2f} s, max {max(lat) if lat else float('nan'):.2f} s", flush=True)
    if hard:
        print(f"quiet user (rms 0.06) under louder echo (rms 0.08): {sum(hard)}/{len(hard)} detected (informational)", flush=True)
    check("6.3 echo + user: every interruption is detected (none before the user spoke)", not missed, missed[:4])
    check("6.3 echo + user: detected within 1.5 s of the first word", lat and max(lat) <= 1.5, lat and max(lat))

    # ---- no reference: the fixed level gate
    fb_false, fb_runs = 0, []
    for v in [0.015, 0.04]:
        for e in [0.05, 0.3]:
            for rt in [0.15, 0.6]:
                for cf in confirms:
                    seed += 1
                    sc = Scenario(f"noref vol{v} err{e} rt{rt} confirm{cf}", "cva_speech_2", v, e, rt, seed, ref=False, confirm=cf)
                    barges, _, _, info, _ = run(sc, transcriber, denoise=use_dn)
                    if info.get("skipped"):
                        continue
                    fb_false += len(barges)
                    if barges:
                        fb_runs.append((sc.name, info))
                    if info["mode"] != "level":
                        check("6.3 no reference: level gate in use", False, info)
    check("6.3 no reference (fallback level gate): zero false barge-ins incl. the pre-buffer silence", fb_false == 0, fb_runs[:3])
    for cf in confirms:
        sc = Scenario(f"noref user confirm{cf}", "cva_speech_2", 0.015, 0.05, 0.4, seed + 1, ref=False,
                      user="user_stop", user_at=5.7, user_rms=0.08, confirm=cf)
        barges, ut, latency, info, _ = run(sc, transcriber, denoise=use_dn)
        if not info.get("skipped"):
            check(f"6.3 no reference: a clearly louder user still barges in (transcript check {cf})",
                  latency is not None and latency <= 1.2, (latency, info))
    print(f"denoise {'on' if use_dn else 'off (unavailable)'}; {time.time() - t_start:.0f} s", flush=True)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
