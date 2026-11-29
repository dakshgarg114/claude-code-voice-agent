"""5.4 live (haiku): two chats with real Claude Code sessions. Chat A gets a slow request (a Bash
`sleep 8`, full access), the user switches to chat B while it works and asks something quick there.
A finishes in the background: its reply is in A (not spoken: the speak tool says it's in the
background), A gets an unread count and a toast, B's answer is spoken. Muted TTS, no mic.

    .venv/bin/python tests/chats_live_test.py
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-chats-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def wait_for(cond, timeout):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.2)
    return False


def main():
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    (data / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": False, "auto_listen": False, "model": "claude-haiku-5-5", "mode": "voice",
        "setup_completed": True, "full_access": True, "unload_models_min": 0}))
    import voice_agent as va

    class NoSTT:                       # no speech models needed for this test
        loaded, last_used = True, time.monotonic()

        def transcribe(self, a, release=False):
            return ""

        def unload(self):
            pass

        def load(self):
            pass

    class NoListener:
        def __init__(self, *a, **k):
            self.vad, self.stream, self.hearing, self.last_frame, self.level = None, None, False, 0, 0

        def start(self):
            pass

        def stop(self):
            pass

        def unload_vad(self):
            return False
    va.Transcriber, va.Listener = NoSTT, NoListener
    from engine import Engine
    events = []
    eng = Engine(events.append)
    eng.start()
    wait_for(lambda: eng.models_ready and eng.client is not None, 60)
    a_id = eng.chat["id"]
    eng.send_text("Run the shell command `sleep 8 && echo LIGHTHOUSE` with Bash, then tell me in one short "
                  "sentence what it printed.")
    sa = eng.session_of(a_id)
    wait_for(lambda: any(m.get("kind") == "tool" for m in sa.chat["messages"]), 60)
    b = eng.new_chat()
    sb = eng.session_of(b["id"])
    eng.send_text("What is two plus two? Answer in three words.")
    check("B answers while A is still working", wait_for(lambda: not sb.busy and any(
        m.get("role") == "assistant" for m in sb.chat["messages"]), 90) and sa.busy,
        [m.get("text") for m in sb.chat["messages"] if m.get("role") == "assistant"][:2])
    check("A finishes in the background", wait_for(lambda: not sa.busy, 120))
    a_text = " ".join(m.get("text", "") for m in sa.chat["messages"] if m.get("role") == "assistant")
    check("A's reply is in A", "LIGHTHOUSE" in a_text.upper(), a_text[-200:])
    check("A was never on screen when it replied, and got an unread count", sa.unread >= 1, sa.unread)
    check("a toast for A", any(e.get("type") == "toast" and e.get("chat_id") == a_id for e in events))
    check("B is still the chat on screen", eng.active is sb)
    check("each chat kept its own Claude Code session", sa.chat.get("session_id") and sb.chat.get("session_id")
          and sa.chat["session_id"] != sb.chat["session_id"])
    eng.shutdown()
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed", flush=True)
    os._exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
