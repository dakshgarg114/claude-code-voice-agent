"""Headless test of items 9/11 (multi-agent orchestration) through the real Engine.

  .venv/bin/python tests/orchestrator_test.py [approve|notify|deny|limit ...]

No window, no mic, muted TTS, throwaway data dir (from engine_test), model claude-haiku-5-5.
  approve: the orchestrator spawns a helper for "17*23", the popup is approved, the helper runs in its
           own session, and its result reaches the orchestrator silently (R1: hidden, nothing spoken).
  notify:  same with notify_when_done=true -> the orchestrator speaks the result.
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


NOTIFY_ASK = ("Use the mcp__app__spawn_agent tool (not the Agent tool) to start one helper agent named calc, with "
              "the task: 'What is 17*23? Reply with just the number.' and why: 'quick arithmetic check'. "
              "Tell me when it's done (so set notify_when_done to true). After calling it, just say you "
              "started it, nothing else.")


def _run_spawn(ask, follow_up=None):
    finished = threading.Event()   # ends the wait: the helper's report was handled by the orchestrator
    state = {"asked": False}

    def on_event(eng, ev):
        if ev["type"] == "turn_done" and ev.get("mode") in ("background", "notify"):
            if follow_up and not state["asked"]:
                state["asked"] = True          # then ask about it, like the user would
                eng.send_text(follow_up)
            else:
                finished.set()
        elif ev["type"] == "turn_done" and state["asked"]:
            finished.set()
        if ev["type"] == "agents":
            for a in ev["tree"]:
                print(f"    agent {a['id']} {a['name']} {a['status']}: {a['activity'][:70]!r}", flush=True)

    # engine_test.run lingers a fixed time; poll for the handled report instead (up to 120 s)
    orig_sleep = engine_test.time.sleep
    engine_test.time = type("T", (), {"sleep": staticmethod(
        lambda s: finished.wait(s) if s > 1 else orig_sleep(s)), "perf_counter": time.perf_counter})
    try:
        eng, events = engine_test.run([ask], linger=120, answer=spawn_only, on_event=on_event)
    finally:
        engine_test.time = time
    msgs = eng.chat["messages"]
    rep = next((i for i, m in enumerate(msgs) if m.get("role") == "user" and m.get("via") == "agent"), None)
    after = msgs[rep + 1:] if rep is not None else []
    trees = [e["tree"] for e in events if e["type"] == "agents" and e["tree"]]
    child = next((a for t in reversed(trees) for a in t if a["status"] == "done"), None)
    prompts = [e for e in events if e["type"] == "prompt"]
    print("  after report:", [(m.get("kind"), m.get("hidden"), m["text"][:50]) for m in after])
    return eng, msgs, rep, after, child, prompts


def test_approve():
    """R1 default: the helper's result reaches the orchestrator silently (hidden, nothing spoken)."""
    print("\n=== approve (quiet) ===")
    eng, msgs, rep, after, child, prompts = _run_spawn(ASK, follow_up="What did the calc agent say?")
    report = msgs[rep] if rep is not None else {}
    ask = next((i for i, m in enumerate(after) if m.get("role") == "user" and not m.get("hidden")), None)
    silent, answer = (after[:ask], after[ask + 1:]) if ask is not None else (after, [])
    after = silent
    return {
        "popup asked for spawn_agent": any(p["prompt"].get("tool") == "spawn_agent" for p in prompts),
        "child finished with 391": bool(child and "391" in (child["result"] or "")),
        "child not marked notify": bool(child and not child.get("notify")),
        "result reached orchestrator": "391" in report.get("text", ""),
        "report message hidden": bool(report.get("hidden")),
        "nothing shown after the report": bool(rep is not None) and not any(not m.get("hidden") for m in after),
        "nothing spoken after the report": not any(m.get("kind") == "speech" and not m.get("hidden")
                                                   for m in after),
        "no visible message mentions 391 before asked": not any(
            "391" in m.get("text", "") for m in msgs[:rep + 1 + len(silent)] if not m.get("hidden")),
        "asked later, it answered 391": any(m.get("role") == "assistant" and "391" in m["text"].replace(",", "")
                                            for m in answer),
        "tree cleared at shutdown": eng.hub.tree() == [],
    }


def test_notify():
    """R1 exception: notify_when_done=true -> the orchestrator answers the result out loud."""
    print("\n=== notify ===")
    eng, msgs, rep, after, child, prompts = _run_spawn(NOTIFY_ASK)
    report = msgs[rep] if rep is not None else {}
    return {
        "child marked notify": bool(child and child.get("notify")),
        "result reached orchestrator": "391" in report.get("text", ""),
        "trigger message hidden": bool(report.get("hidden")),
        "orchestrator spoke 391": any(m.get("kind") == "speech" and not m.get("hidden")
                                      and "391" in m["text"].replace(",", "") for m in after),
    }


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
    which = sys.argv[1:] or ["limit", "deny", "approve", "notify"]
    results = {}
    for name in which:
        results[name] = {"approve": test_approve, "notify": test_notify, "deny": test_deny,
                         "limit": test_limit}[name]()
    print("\n=== results ===")
    failed = 0
    for name, checks in results.items():
        for k, v in checks.items():
            print(f"  {'PASS' if v else 'FAIL'}  {name}: {k}")
            failed += not v
    print("ALL PASS" if not failed else f"{failed} FAILED", flush=True)
    os._exit(1 if failed else 0)
