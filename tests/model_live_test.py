"""5.6 live (haiku, then one short sonnet reply): the model picker switches a live session in place
(same Claude Code process and session), and slash commands typed in the composer work: /context goes
through Claude Code, /model is handled by the app. Muted TTS, no mic, throwaway data dir.

    .venv/bin/python tests/model_live_test.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-model-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
RES = []


def check(name, ok, detail=""):
    RES.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:240]}", flush=True)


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
        "cwd": "/tmp", "mute": True, "auto_listen": False, "model": "haiku", "mode": "typing",
        "setup_completed": True, "unload_models_min": 0}))
    import voice_agent as va

    class NoSTT:
        loaded, last_used = True, time.monotonic()
        def transcribe(self, a, release=False): return ""
        def unload(self): pass
        def load(self): pass

    class NoListener:
        def __init__(self, *a, **k):
            self.vad, self.stream, self.hearing, self.last_frame, self.level = None, None, False, 0, 0
        def start(self): pass
        def stop(self): pass
        def unload_vad(self): return False
    va.Transcriber, va.Listener = NoSTT, NoListener
    from engine import Engine
    events = []
    eng = Engine(events.append)
    eng.start()
    wait_for(lambda: eng.models_ready and eng.client is not None, 60)
    sess = eng.active

    def replies():
        return [m for m in sess.chat["messages"] if m.get("role") == "assistant"]
    eng.send_text("Reply with just the word ready.")
    wait_for(lambda: replies() and not sess.busy, 90)
    check("first reply on Haiku", sess.chat.get("last_model") == "claude-haiku-5-5", sess.chat.get("last_model"))
    check("Claude Code's commands and models were read", eng.cli_info.get("commands") and eng.cli_info.get("models"),
          [m["value"] for m in eng.cli_info.get("models") or []])
    client, sid = sess.client, sess.chat.get("session_id")
    eng.set_chat_model("sonnet")
    time.sleep(1.5)
    n = len(replies())
    eng.send_text("Reply with just the word again.")
    wait_for(lambda: len(replies()) > n and not sess.busy, 90)
    check("after the picker, the next reply is on Sonnet", sess.chat.get("last_model") == "claude-sonnet-5-5",
          sess.chat.get("last_model"))
    check("same Claude Code process and session (no restart)", sess.client is client
          and sess.chat.get("session_id") == sid)
    n = len(sess.chat["messages"])
    eng.send_text("/context")
    wait_for(lambda: not sess.busy and any("Context Usage" in (m.get("text") or "") for m in sess.chat["messages"][n:]), 60)
    check("/context shows Claude Code's context breakdown", any("Context Usage" in (m.get("text") or "")
                                                               for m in sess.chat["messages"][n:]))
    eng.send_text("/model haiku")
    check("/model haiku switches back (handled by the app)", wait_for(lambda: sess.chat.get("model") == "haiku", 10))
    eng.shutdown()
    print(f"\n{sum(RES)}/{len(RES)} passed", flush=True)
    os._exit(0 if all(RES) else 1)


if __name__ == "__main__":
    main()
