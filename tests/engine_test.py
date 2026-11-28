"""Headless test of the app engine: no window, no mic, muted TTS, throwaway data dir.

  .venv/bin/python tests/engine_test.py "message one" "message two" [--linger 20] [--model claude-haiku-5-5]

Prints every event the UI would get (except level/status spam) and exits. Uses its own temp data
dir, so the real app's chats and settings are never touched.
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
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="voice-agent-test-")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))


def run(lines, linger=0.0, model="claude-haiku-5-5", settings=None, on_event=None, answer=None):
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    data.mkdir(parents=True, exist_ok=True)
    (data / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": True, "auto_listen": False, "model": model, **(settings or {})}))
    from engine import Engine

    events, done = [], threading.Event()
    eng = None

    def emit(ev):
        events.append(ev)
        if ev["type"] in ("level", "status"):
            return
        if ev["type"] == "message":
            m = ev["message"]
            hid = " (hidden: repeats speech)" if m.get("dup") else ""
            print(f"  [{m['role']}/{m.get('kind', '')}]{hid} {m['text'][:160]}", flush=True)
        elif ev["type"] == "message_update":
            m = ev["message"]
            print(f"  [update #{ev['index']}] dup={m.get('dup')} {m['text'][:80]}", flush=True)
        elif ev["type"] == "prompt":
            print(f"  [prompt] {json.dumps(ev)[:300]}", flush=True)
            if answer:
                threading.Thread(target=lambda: eng.answer_prompt(ev["prompt"]["id"], answer(ev["prompt"])),
                                 daemon=True).start()
        elif ev["type"] == "turn_done":
            print(f"  [turn_done] took {ev['took']}s spoke_after {ev['spoke_after']}", flush=True)
            done.set()
        else:
            print(f"  [{ev['type']}] {json.dumps(ev)[:200]}", flush=True)
        if on_event:
            on_event(eng, ev)

    eng = Engine(emit)
    eng.start()
    while eng.turns is None:
        time.sleep(0.05)
    for line in lines:
        print(f"> {line}", flush=True)
        done.clear()
        eng.send_text(line)
        if not done.wait(180):
            print("  TIMEOUT waiting for turn_done")
    time.sleep(linger)
    eng.shutdown()
    return eng, events


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("lines", nargs="+")
    ap.add_argument("--linger", type=float, default=0)
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--full-access", action="store_true")
    a = ap.parse_args()
    run(a.lines, a.linger, a.model, settings={"full_access": a.full_access})
    os._exit(0)
