"""R8: voice mode / typing mode, through the real Engine (haiku, muted TTS, throwaway data dir).

  .venv/bin/python tests/mode_test.py

Typing mode at launch (mic not started, no speech, written replies), switch to voice (mic back on,
spoken reply, mode note delivered), back to typing, then "switch to voice mode" through the app tool.

The engine's set_listening is replaced by a recorder, so the real mic can never open; the test checks
that it would (or wouldn't) have been turned on.
"""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
data = Path(tempfile.mkdtemp(prefix="voice-agent-mode-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(data)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))
(data / "settings.json").write_text(json.dumps({
    "cwd": "/tmp", "mute": True, "auto_listen": True, "setup_completed": True, "mode": "typing",
    "model": "claude-haiku-5-5"}))

from engine import Engine  # noqa: E402

events, done = [], threading.Event()


def emit(ev):
    events.append(ev)
    if ev["type"] == "turn_done":
        done.set()
    if ev["type"] == "message":
        m = ev["message"]
        print(f"  [{m['role']}/{m.get('kind', '')}] {m['text'][:120]}", flush=True)


eng = Engine(emit)
listen_calls = []


def fake_listen(on):          # never the real mic
    listen_calls.append(bool(on))
    eng.listening = bool(on)
    return eng.listening


eng.set_listening = fake_listen
eng.start()
while eng.turns is None:
    time.sleep(0.05)


def turn(text):
    done.clear()
    start = len(eng.chat["messages"])
    print(f"> {text}", flush=True)
    eng.send_text(text)
    done.wait(180)
    time.sleep(0.5)
    return eng.chat["messages"][start:]


results = {}
for _ in range(600):                      # wait for the speech models (needed to decide on the mic)
    if eng.models_ready:
        break
    time.sleep(0.1)
results["typing at launch: mic not started"] = eng.models_ready and listen_calls == []

msgs = turn("Tell me two facts about the moon.")
results["typing: no speech"] = not any(m.get("kind") == "speech" for m in msgs)
results["typing: written reply"] = any(m.get("kind") == "text" and len(m["text"]) > 20 for m in msgs)
results["typing: speak never refused (not even tried)"] = not any(m.get("kind") == "refused" for m in msgs)
results["typing: session built with the typing prompt"] = eng.client_key[-1] is True

eng.set_mode("voice")
results["voice: mode saved"] = json.loads((data / "settings.json").read_text())["mode"] == "voice"
results["voice: mic turned back on"] = listen_calls == [True]
results["voice: note queued for Claude"] = bool(eng.pending_note) and "voice mode" in eng.pending_note
msgs = turn("Say hello in one short sentence.")
results["voice: reply spoken"] = any(m.get("kind") == "speech" for m in msgs)
results["voice: note delivered"] = eng.pending_note is None

eng.set_mode("typing")
results["typing again: mode saved, mic off"] = (json.loads((data / "settings.json").read_text())["mode"] == "typing"
                                                and listen_calls == [True, False])
msgs = turn("Say hello again.")
results["typing again: no speech"] = not any(m.get("kind") == "speech" for m in msgs) and \
    any(m.get("kind") == "text" for m in msgs)

turn("Switch to voice mode please.")       # the app tool, as if said or typed by the user
for _ in range(50):
    if eng.settings.get("mode") == "voice":
        break
    time.sleep(0.2)
results["command: 'switch to voice mode' used set_mode"] = eng.settings.get("mode") == "voice" and \
    listen_calls == [True, False, True]

eng.shutdown()
failed = 0
for k, v in results.items():
    print(f"  {'PASS' if v else 'FAIL'}  {k}")
    failed += not v
print("ALL PASS" if not failed else f"{failed} FAILED", flush=True)
os._exit(1 if failed else 0)
