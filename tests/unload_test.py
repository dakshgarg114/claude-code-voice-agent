"""5.2: voice models are unloaded when idle and reloaded on demand, without losing the first utterance.

    .venv/bin/python tests/unload_test.py

Real Parakeet + Silero, an unmuted TTS server that is only warmed up (it never plays anything), no
mic, throwaway data dir. "Unload after" is set to 0.1 min (6 s) and the idle check runs every 1 s.
Measures RAM (this process + the TTS server) loaded vs idle, the STT reload time and the extra delay
the first utterance after an unload sees.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-unload-")
os.environ["CVA_IDLE_CHECK_S"] = "1"
os.environ.pop("VOICE_AGENT_TEST_MUTE", None)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np  # noqa: E402

from memory_soak import load_wav, phys_footprint  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    PASS, FAIL = PASS + bool(ok), FAIL + (not ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


def tts_pids():
    out = subprocess.run(["pgrep", "-P", str(os.getpid()), "-f", "python.* [^ ]*tts/server.py$"],
                         capture_output=True, text=True)
    return [int(x) for x in out.stdout.split()]


def mb(pid=None):
    return phys_footprint(pid) / 2**20


def feed(eng, audio):
    tail = np.zeros(int(1.6 * 16000), dtype=np.float32)
    a = np.concatenate([audio, tail])
    for i in range(0, len(a), 512):
        eng.feed_remote_audio(a[i:i + 512])
        time.sleep(0.032)


def main():
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    # mute=False so the shared TTS server loads Kokoro (it is only warmed up; nothing is spoken)
    (data / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": False, "auto_listen": False, "model": "claude-haiku-5-5", "mode": "voice",
        "setup_completed": True, "record_voice": False, "unload_models_min": 0}))
    from engine import Engine

    eng = Engine(lambda ev: None)
    eng.start()
    t = time.time()
    while not eng.models_ready and time.time() - t < 180:
        time.sleep(0.2)
    check("models load", eng.models_ready)
    finals = []
    eng.utterance_hook = lambda text: finals.append((time.monotonic(), text))
    eng._call(eng.voice.warm()).result(timeout=120)
    time.sleep(10)          # Kokoro loads in the server's background thread
    pids = tts_pids()
    check("one shared TTS server", len(pids) == 1, f"pids={pids}")
    tts_mb = mb(pids[0]) if pids else 0
    clip = load_wav(ROOT / "tests" / "two_part_question.wav")
    feed(eng, clip[:int(3.5 * 16000)])
    time.sleep(2)
    loaded_app = mb()
    print(f"loaded: app {loaded_app:.0f} MB + TTS server {tts_mb:.0f} MB = {loaded_app + tts_mb:.0f} MB", flush=True)
    check("transcript before unload", bool(finals), repr(finals[-1][1] if finals else None))

    # setting 0 = never: nothing unloads
    time.sleep(4)
    check("0 = never unload", eng.stt.loaded and eng.voice.running)

    eng.update_settings({"unload_models_min": 0.1})
    t = time.time()
    while (eng.stt.loaded or eng.voice.running) and time.time() - t < 30:
        time.sleep(0.5)
    time.sleep(2)
    idle_app = mb()
    info = eng.models_info()
    check("STT unloaded when idle", not info["stt_loaded"], json.dumps(info))
    check("VAD unloaded (mic off, no audio)", not info["vad_loaded"])
    check("TTS server stopped when idle", not info["tts_running"] and not tts_pids())
    print(f"idle: app {idle_app:.0f} MB, TTS server 0 MB (was {loaded_app + tts_mb:.0f} MB)", flush=True)
    check("idle RAM is much lower", idle_app + 0 < (loaded_app + tts_mb) - 1000,
          f"{loaded_app + tts_mb:.0f} -> {idle_app:.0f} MB")

    # the first utterance after an unload is transcribed in full (buffered while STT reloads)
    n = len(finals)
    t_end_audio = None
    t0 = time.monotonic()
    feed(eng, clip[:int(3.5 * 16000)])
    t_end_audio = time.monotonic()
    t = time.time()
    while len(finals) == n and time.time() - t < 60:
        time.sleep(0.1)
    got = finals[n][1] if len(finals) > n else ""
    check("first utterance after unload not lost", "claude" in got.lower() or "files" in got.lower(), repr(got))
    reload_s = eng.model_stats.get("stt_reload_s")
    speech_end = t_end_audio - 1.6
    extra = (finals[n][0] - speech_end) if len(finals) > n else None
    print(f"STT reload took {reload_s}s (started when speech began); final transcript came "
          f"{extra:.2f}s after the speech ended (1.0 s of it is the pause-to-send silence)"
          if extra is not None else "", flush=True)
    check("STT reloaded on demand", eng.stt.loaded and eng.model_stats["reloads"] >= 1)

    # TTS comes back on demand
    t = time.perf_counter()
    eng.wake_voice()
    while not eng.voice.running and time.perf_counter() - t < 60:
        time.sleep(0.05)
    tts_start = time.perf_counter() - t
    check("TTS server restarts on demand", eng.voice.running, f"{tts_start:.2f}s to start the server")
    # Kokoro's load time inside the restarted server (what the first reply after an unload waits for
    # at most): measured with an offline render, which loads the model the same way (no audio out)
    t = time.perf_counter()
    subprocess.run([sys.executable, str(ROOT / "tts" / "server.py"), "--render",
                    os.path.join(tempfile.gettempdir(), "cva-unload-render.wav"), "Okay."],
                   capture_output=True, timeout=180)
    kokoro_s = time.perf_counter() - t
    with open(data / "unload_numbers.json", "w") as f:
        json.dump({"loaded_mb": round(loaded_app + tts_mb), "tts_mb": round(tts_mb), "idle_mb": round(idle_app),
                   "stt_reload_s": reload_s, "first_utterance_extra_s": extra and round(extra, 2),
                   "tts_start_s": round(tts_start, 2), "kokoro_load_and_render_s": round(kokoro_s, 2)}, f)
    print("numbers:", (data / "unload_numbers.json").read_text(), flush=True)
    eng._call(eng.voice.close()).result(timeout=5)
    print(f"{PASS} passed, {FAIL} failed", flush=True)
    os._exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
