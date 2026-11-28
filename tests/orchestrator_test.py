"""Headless test of items 9/11 (multi-agent orchestration) through the real Engine.

  .venv/bin/python tests/orchestrator_test.py [approve|deny|limit ...]

No window, no mic, muted TTS, throwaway data dir (from engine_test), model claude-haiku-5-5.
  approve: the orchestrator spawns a helper for "17*23", the popup is approved, the helper runs in its
           own session, its result reaches the orchestrator, and the orchestrator speaks it.
  deny:    the popup is answered "no" -> no agent is created.
  limit:   max_agents=0 -> refused without any popup.
"""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
import engine_test  # noqa: E402  (sets a temp data dir and sys.path)

ASK = ("Use the mcp__app__spawn_agent tool (not the Agent tool) to start one helper agent named calc, with the task: "
       "'What is 17*23? Reply with just the number.' and why: 'quick arithmetic check'. "
       "After calling it, just say you started it, nothing else.")


def spawn_only(prompt):
    return prompt.get("tool") == "spawn_agent"


def test_approve():
    print("\n=== approve ===")
    spoke = threading.Event()      # ends the wait: report handled (spoken or not)
    said = threading.Event()       # the orchestrator spoke 391 after the report

    def on_event(eng, ev):
        if ev["type"] == "turn_done" and any(x.get("via") == "agent" for x in eng.chat["messages"]):
            spoke.set()
        if ev["type"] == "message":
            m = ev["message"]
            if m.get("role") == "assistant" and m.get("kind") == "speech" and "391" in m["text"].replace(",", ""):
                if any(x.get("via") == "agent" for x in eng.chat["messages"] if x.get("role") == "user"):
                    said.set()
        if ev["type"] == "agents":
            for a in ev["tree"]:
                print(f"    agent {a['id']} {a['name']} {a['status']}: {a['activity'][:70]!r}", flush=True)

    # engine_test.run lingers a fixed time; poll for the spoken result instead (up to 120 s)
    orig_sleep = engine_test.time.sleep
    engine_test.time = type("T", (), {"sleep": staticmethod(
        lambda s: spoke.wait(s) if s > 1 else orig_sleep(s)), "perf_counter": time.perf_counter})
    try:
        eng, events = engine_test.run([ASK], linger=120, answer=spawn_only, on_event=on_event)
    finally:
        engine_test.time = time
    prompts = [e for e in events if e["type"] == "prompt"]
    trees = [e["tree"] for e in events if e["type"] == "agents" and e["tree"]]
    last = trees[-1] if trees else []
    users = [m for m in eng.chat["messages"] if m.get("role") == "user"]
    reports = [m for m in users if m.get("via") == "agent"]
    child = next((a for t in reversed(trees) for a in t if a["status"] == "done"), None)
    ok = {
        "popup asked for spawn_agent": any(p["prompt"].get("tool") == "spawn_agent" for p in prompts),
        "child finished with 391": bool(child and "391" in (child["result"] or "")),
        "result reached orchestrator": any("391" in m["text"] for m in reports),
        "orchestrator spoke 391": said.is_set(),
        "tree cleared at shutdown": eng.hub.tree() == [],
    }
    print("  last tree:", [(a["id"], a["name"], a["status"], (a["result"] or "")[:40]) for a in last])
    return ok


def test_deny():
    print("\n=== deny ===")
    eng, events = engine_test.run([ASK], answer=lambda p: False)
    prompts = [e for e in events if e["type"] == "prompt"]
    trees = [e["tree"] for e in events if e["type"] == "agents"]
    return {
        "popup asked for spawn_agent": any(p["prompt"].get("tool") == "spawn_agent" for p in prompts),
        "no agent ran": not any(a["status"] in ("running", "done") for t in trees for a in t),
        "tree empty after denial": bool(trees) and trees[-1] == [],
    }


def test_limit():
    print("\n=== limit ===")
    eng, events = engine_test.run([ASK], settings={"max_agents": 0}, answer=lambda p: True)
    prompts = [e for e in events if e["type"] == "prompt"]
    tools = [e["message"]["text"] for e in events
             if e["type"] == "message" and e["message"].get("kind") == "tool"]
    return {
        "spawn_agent was called": any("spawn_agent" in t for t in tools),
        "no popup": not prompts,
        "no agent created": not any(e["tree"] for e in events if e["type"] == "agents"),
    }


if __name__ == "__main__":
    which = sys.argv[1:] or ["limit", "deny", "approve"]
    results = {}
    for name in which:
        results[name] = {"approve": test_approve, "deny": test_deny, "limit": test_limit}[name]()
    print("\n=== results ===")
    failed = 0
    for name, checks in results.items():
        for k, v in checks.items():
            print(f"  {'PASS' if v else 'FAIL'}  {name}: {k}")
            failed += not v
    print("ALL PASS" if not failed else f"{failed} FAILED", flush=True)
    os._exit(1 if failed else 0)
