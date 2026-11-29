"""4.7 live: the orchestrator (claude-haiku-5-5) turns spoken-style requests into schedules, and a due
reminder becomes a chat note. Headless engine, muted, no mic, throwaway data dir.

  .venv/bin/python tests/schedules_live_test.py
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
import engine_test  # noqa: E402

eng, events = engine_test.run([
    "Remind me in 2 minutes to stretch. Just confirm in a few words.",
    "Every weekday at 9 in the morning, have a helper check the weather in London and tell me the result. "
    "Just confirm in a few words.",
], linger=5)
items = eng.schedules.items
rem = next((i for i in items if i["kind"] == "reminder"), None)
task = next((i for i in items if i["kind"] == "task"), None)
checks = {
    "reminder created ~2 min ahead": bool(rem) and 60 <= rem["next"] - time.time() <= 180 and "stretch" in rem["text"].lower(),
    "weekday task created with cron 0 9 * * 1-5": bool(task) and task.get("cron") == "0 9 * * 1-5",
    "task asks to be told (notify)": bool(task) and task.get("notify") is True,
}
if rem:     # make it due now and run one scheduler tick on the engine's loop
    import asyncio
    rem["next"] = time.time() - 1
    asyncio.run_coroutine_threadsafe(eng._schedule_tick(), eng.loop).result(10)
    checks["due reminder became a chat note"] = any(m.get("role") == "app" and "stretch" in m["text"].lower()
                                                    for m in eng.chat["messages"])
print("schedules:", [eng.schedules.line(i) for i in items])
for k, v in checks.items():
    print(f"  {'PASS' if v else 'FAIL'}  {k}")
bad = [k for k, v in checks.items() if not v]
print("ALL PASS" if not bad else f"{len(bad)} FAILED", flush=True)
os._exit(1 if bad else 0)
