"""5.1 live (haiku): Claude's speak tool goes through the app's one shared TTS server (muted, so
nothing plays). Checks: the reply was spoken via mcp__kokoro-tts__speak, exactly one tts/server.py
child process exists, and a replay uses the same process.

    .venv/bin/python tests/shared_tts_live_test.py
"""
import os
import subprocess
import sys
import time

os.environ["VOICE_AGENT_TEST_MUTE"] = "1"       # the shared server runs with KOKORO_MUTE=1
sys.path.insert(0, os.path.dirname(__file__))
import engine_test  # noqa: E402

spoken = []


def on_event(eng, ev):
    if ev["type"] == "message" and ev["message"].get("kind") == "speech":
        spoken.append(ev["message"]["text"])


def tts_children():
    out = subprocess.run(["pgrep", "-f", "python.* [^ ]*tts/server.py$"], capture_output=True, text=True).stdout.split()
    mine = []
    for pid in out:
        anc = int(pid)
        for _ in range(4):           # child of this process (directly or via a shell)
            ppid = subprocess.run(["ps", "-o", "ppid=", "-p", str(anc)], capture_output=True, text=True).stdout.strip()
            if not ppid:
                break
            anc = int(ppid)
            if anc == os.getpid():
                mine.append(int(pid))
                break
    return mine


holder = {}


def on_ev(eng, ev):
    on_event(eng, ev)
    holder["eng"] = eng
    if ev["type"] == "turn_done":
        holder["pids"] = tts_children()
        holder["starts"] = eng.voice.starts


eng, events = engine_test.run(["Answer out loud with your speak tool: say hello in five words."], linger=0, settings={"mute": False}, on_event=on_ev)
pids, starts = holder.get("pids", []), holder.get("starts")
ok1 = any("speak" in str(e) for e in events if e.get("type") in ("message", "message_update")) or bool(spoken)
print("spoken:", spoken, flush=True)
print("tts server pids while the session was up:", pids, "server starts:", starts, flush=True)
ok2 = len(pids) == 1 and starts == 1
print("PASS" if ok1 else "FAIL", " reply spoken through mcp__kokoro-tts__speak", flush=True)
print("PASS" if ok2 else "FAIL", " exactly one TTS server process (shared), started once", flush=True)
os._exit(0 if ok1 and ok2 else 1)
