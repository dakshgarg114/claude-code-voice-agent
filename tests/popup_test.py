"""Headless test of permission and question popups (item 14) and full access (item 1).

  .venv/bin/python tests/popup_test.py
"""
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_test  # noqa: E402  (sets up a temp data dir)

target = Path("/tmp/voice-agent-dev-popup-test.txt")
target.unlink(missing_ok=True)


def voice_answer(eng, ev):
    if ev["type"] == "prompt" and ev["prompt"]["kind"] == "question":
        threading.Timer(0.3, lambda: eng.send_text("option two", via="voice")).start()


print("== permission popup, answered by click (allow)")
engine_test.run([f"Use the Write tool to create {target} containing the word hello. Then speak one short sentence."],
                answer=lambda p: True if p["kind"] == "permission" else None)
print("file written:", target.exists(), flush=True)
target.unlink(missing_ok=True)

print("== question popup, answered by voice ('option two')")
engine_test.run(["Use the AskUserQuestion tool to ask me which colour I prefer, with exactly two options: Red, Blue. "
                 "Then speak my answer in one sentence."], on_event=voice_answer)

print("== full access: no popup expected")
_, events = engine_test.run([f"Use the Write tool to create {target} containing hi. Then speak one short sentence."],
                            settings={"full_access": True})
print("popups:", sum(e["type"] == "prompt" for e in events), "file written:", target.exists(), flush=True)
target.unlink(missing_ok=True)
os._exit(0)
