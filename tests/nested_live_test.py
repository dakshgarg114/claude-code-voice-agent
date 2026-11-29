"""5.5 live (haiku): a nested helper tree. The orchestrator starts "coordinator", which starts "owl"
(quick) and "poet" (runs `sleep 20` first). The coordinator must not be marked done, or report a
result, before poet has finished; its final result must contain both children's work, and the
orchestrator gets exactly one report from it. No mic, muted TTS, throwaway data dir.

    .venv/bin/python tests/nested_live_test.py
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-nested-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:400]) if detail else ''}", flush=True)


def wait_for(cond, timeout):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.5)
    return False


TASK = ("Start exactly ONE helper with spawn_agent, named 'coordinator', with this task (pass it word for word): "
        "'Use spawn_agent to start two helpers of your own. Helper owl: reply with one short fact about owls. "
        "Helper poet: first run the shell command sleep 20 with Bash, then reply with a two-line poem about owls. "
        "Start both, then wait: their results come to you automatically as messages. When you have BOTH, reply "
        "with the owl fact and the full poem.' Don't do anything else and don't wait for it.")


def main():
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    (data / "settings.json").write_text(json.dumps({
        "cwd": "/tmp", "mute": True, "auto_listen": False, "model": "claude-haiku-5-5", "mode": "typing",
        "setup_completed": True, "full_access": True, "auto_approve_helpers": True, "unload_models_min": 0}))
    import voice_agent as va

    class NoSTT:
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
    eng.send_text(TASK)
    hub = eng.hub

    def by_name(n):
        return next((a for a in hub.agents.values() if a.name == n), None)
    ok = wait_for(lambda: by_name("coordinator") and by_name("poet") and by_name("owl"), 180)
    check("the tree was built (coordinator -> owl, poet)", ok, [(a.name, a.parent, a.status) for a in hub.agents.values()])
    if not ok:
        eng.shutdown()
        os._exit(1)
    coord, owl, poet = by_name("coordinator"), by_name("owl"), by_name("poet")
    check("owl and poet are the coordinator's children", owl.parent == coord.id and poet.parent == coord.id)
    early = []

    def watch():
        if coord.status == "done" and poet.status != "done":
            early.append(("coordinator done while poet", poet.status))
        return coord.status in ("done", "error", "stopped")
    t0 = time.time()
    while time.time() - t0 < 300 and not watch():
        time.sleep(0.3)
    check("coordinator finished", coord.status == "done", coord.status)
    check("never done while poet was still working", not early, early)
    check("done after both children", coord.ended and poet.ended and owl.ended and coord.ended >= poet.ended)
    res = coord.result or ""
    check("final result has the owl fact and the poem", "owl" in res.lower() and len(res.splitlines()) >= 2, res[:300])
    time.sleep(5)
    reports = [m for m in eng.chat["messages"] if m.get("hidden") and "coordinator finished" in (m.get("text") or "")]
    check("the orchestrator got exactly one report from the coordinator", len(reports) == 1, len(reports))
    check("the report carries the final result, not an interim one",
          reports and "still waiting" not in reports[0]["text"].lower(), reports[0]["text"][:200] if reports else None)
    eng.shutdown()
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed", flush=True)
    os._exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
