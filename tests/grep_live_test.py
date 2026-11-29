"""5.9 live (haiku): in a CVA session the Grep tool is available and works (it used to fail with
"No such tool available: Grep"), and Settings > Tools lists the session's MCP servers.
Muted, typing mode, throwaway data dir and workspace.

    .venv/bin/python tests/grep_live_test.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-grep-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
RES = []


def check(name, ok, detail=""):
    RES.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:300]}", flush=True)


def wait_for(cond, timeout):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.3)
    return False


def main():
    ws = Path(tempfile.mkdtemp(prefix="cva-grep-ws-"))
    (ws / "alpha.txt").write_text("nothing here\n")
    (ws / "beta.txt").write_text("the ZEBRA lives here\n")
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    (data / "settings.json").write_text(json.dumps({
        "cwd": str(ws), "mute": True, "auto_listen": False, "model": "haiku", "mode": "typing",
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
    eng = Engine(lambda ev: None)
    eng.start()
    wait_for(lambda: eng.models_ready and eng.client is not None, 60)
    sess = eng.active
    eng.send_text("Use the Grep tool (not Bash) to find which file in this folder contains the word ZEBRA. "
                  "Reply with just the file name.")
    wait_for(lambda: not sess.busy and any(m.get("role") == "assistant" and m.get("kind") == "text"
                                           for m in sess.chat["messages"]), 120)
    tools = [m for m in sess.chat["messages"] if m.get("kind") == "tool"]
    grep = [m for m in tools if m.get("tool") == "Grep"]
    check("Claude used Grep", bool(grep), [(m.get("tool"), m.get("text")) for m in tools])
    check("…and it worked (no 'No such tool')", grep and not grep[0].get("error") and "beta" in (grep[0].get("output") or ""),
          grep[0].get("output") if grep else None)
    reply = " ".join(m["text"] for m in sess.chat["messages"] if m.get("role") == "assistant" and m.get("kind") == "text")
    check("the reply names beta.txt", "beta" in reply, reply[-120:])
    wait_for(lambda: eng.mcp_status, 20)
    names = [m["name"] for m in eng.tools_overview()["mcp"]]
    check("Settings > Tools lists the session's MCP servers", "kokoro-tts" in names and "app" in names, names)
    eng.shutdown()
    print(f"\n{sum(RES)}/{len(RES)} passed", flush=True)
    os._exit(0 if all(RES) else 1)


if __name__ == "__main__":
    main()
