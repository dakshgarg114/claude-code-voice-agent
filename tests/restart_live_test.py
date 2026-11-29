"""4.3 live: a real helper (claude-haiku-5-5) keeps running when the app quits and is picked up again.

  .venv/bin/python tests/restart_live_test.py

Engine A (headless, muted, no mic, throwaway data dir, full access + auto-approve so no popups) asks the
orchestrator to start a helper that runs `sleep 8` and replies DONE. While it sleeps, engine A shuts
down (the app quits). The runner must still be alive. Engine B then starts on the same data dir: it
must reattach to the helper and receive its result (silently, as a background update).
"""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-restart-live-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

ws = DATA / "ws"
ws.mkdir()
(DATA / "settings.json").write_text(json.dumps({
    "cwd": str(ws), "mute": True, "auto_listen": False, "model": "claude-haiku-5-5", "setup_completed": True,
    "full_access": True, "auto_approve_helpers": True}))

from engine import Engine  # noqa: E402
import orchestrator  # noqa: E402

ASK = ("Use the mcp__app__spawn_agent tool (not the Agent tool) to start one helper named sleeper with the "
       "task: 'Use the Bash tool to run: sleep 8. Then reply with just the word DONE.' and why: 'restart "
       "test'. After calling it, just say started, nothing else.")
checks = {}


def make(name):
    events = []

    def emit(ev):
        events.append(ev)
        if ev["type"] == "agents":
            for a in ev["tree"]:
                print(f"  [{name}] agent {a['id']} {a['status']}: {a['activity'][:60]!r}", flush=True)
        elif ev["type"] == "message":
            m = ev["message"]
            print(f"  [{name}] {m['role']}/{m.get('kind', '')}{' (hidden)' if m.get('hidden') else ''}: "
                  f"{m['text'][:100]}", flush=True)
    eng = Engine(emit)
    eng.start()
    return eng, events


def wait(pred, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.2)
    return False


a_eng, _ = make("A")
time.sleep(2)
a_eng.send_text(ASK)
ok = wait(lambda: any(a.status == "running" and a.run_id and a.writer for a in a_eng.hub.agents.values()), 90)
checks["helper started in a runner"] = ok
agent = next(iter(a_eng.hub.agents.values()), None)
time.sleep(3)                       # it's now inside `sleep 8`
st = orchestrator._read_json(a_eng.hub._adir(agent) / "runner.json") if agent else {}
pid = (st or {}).get("pid")
a_eng.shutdown()                    # the app quits
time.sleep(1)
checks["runner alive after the app quit"] = bool(pid) and orchestrator._pid_alive(pid)
print("runner pid", pid, "alive:", checks["runner alive after the app quit"], flush=True)

b_eng, b_events = make("B")         # the app starts again
ok = wait(lambda: agent and agent.id in b_eng.hub.agents, 20)
b = b_eng.hub.agents.get(agent.id) if agent else None
checks["restored into the tree"] = bool(ok and b)
ok = wait(lambda: b is not None and b.status == "done", 60)   # over the socket, not the runner idle exit (120 s)
checks["reattached and finished with DONE"] = bool(ok and "DONE" in (b.result or "").upper())
checks["no interrupted popup"] = not any(e["type"] == "prompt" for e in b_events)
checks["result reached the new orchestrator silently"] = wait(lambda: any(
    e["type"] == "message" and e["message"].get("hidden") and "sleeper finished" in e["message"]["text"]
    for e in b_events), 30)
b_eng.shutdown()
print("\n=== results ===")
for k, v in checks.items():
    print(f"  {'PASS' if v else 'FAIL'}  {k}")
bad = [k for k, v in checks.items() if not v]
print("ALL PASS" if not bad else f"{len(bad)} FAILED", flush=True)
os._exit(1 if bad else 0)
