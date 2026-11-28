"""Items 18, 19, 21 headlessly: usage tracking, voice control of the app, Remote Control availability.

  .venv/bin/python tests/app_control_test.py
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_test  # noqa: E402

seen = []
eng, events = engine_test.run([
    "Rename this chat to Weather test, then open the usage panel, then say done.",
    "Turn smart end of turn on, then start a new chat. Say one short sentence first.",
], linger=8, answer=lambda p: True)
for e in events:
    if e["type"] in ("usage", "remote", "ui", "chat_title", "settings", "chat"):
        d = {k: v for k, v in e.items() if k not in ("chats", "chat", "settings")}
        if e["type"] == "settings":
            d["smart_turn"] = e["settings"].get("smart_turn")
        if e["type"] == "chat":
            d["new_chat_messages"] = len(e["chat"]["messages"])
        print("EVENT", json.dumps(d)[:300], flush=True)
print("smart_turn setting:", eng.settings.get("smart_turn"), flush=True)
print("files:", eng.ws_list(), flush=True)
sys.stdout.flush()
os._exit(0)
