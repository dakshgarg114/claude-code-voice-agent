"""Item 3: replay regenerates speech from a message's text through the app's own (muted) voice.

  .venv/bin/python tests/replay_test.py
"""
import asyncio
import os
import sys
from pathlib import Path

os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_test  # noqa: E402

eng, events = engine_test.run(["Say hello in one short spoken sentence."])
idx = next(i for i, m in enumerate(eng.chat["messages"]) if m.get("kind") == "speech")
text = eng.chat["messages"][idx]["text"]
fut = asyncio.run_coroutine_threadsafe(eng.voice.speak(text, interrupt=True), eng.loop)
print("replay result:", fut.result(timeout=60), flush=True)
print("replay() accepted:", eng.replay(idx), "| refuses user message:", not eng.replay(0), flush=True)
os._exit(0)
