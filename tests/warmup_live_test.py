"""4.5 live: one real warm-up "hi" (claude-haiku-5-5, no tools, no MCP, a throwaway session that isn't
saved) through Engine.warmup(). Throwaway data dir; nothing is shown or spoken.

  .venv/bin/python tests/warmup_live_test.py
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-warmup-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
from engine import Engine  # noqa: E402

events = []
eng = Engine(events.append)
t0 = time.time()
res = asyncio.run(eng.warmup())
took = time.time() - t0
w = eng.usage_window.public()
checks = {
    "warm-up answered": res.get("ok") is True,
    "a window is active afterwards": w["active"] and w["reset"] and w["reset"] > time.time(),
    "warmed_at recorded": bool(w["warmed_at"]),
    "no chat messages": not eng.chat["messages"],
    "usage_window event emitted": any(e["type"] == "usage_window" for e in events),
}
print(f"took {took:.1f}s, result {res}, window {w}")
for k, v in checks.items():
    print(f"  {'PASS' if v else 'FAIL'}  {k}")
bad = [k for k, v in checks.items() if not v]
print("ALL PASS" if not bad else f"{len(bad)} FAILED", flush=True)
os._exit(1 if bad else 0)
