"""Round 4 offline checks (no Claude, no mic, no audio, throwaway data dirs).

  .venv/bin/python tests/round4_test.py            # every group
  .venv/bin/python tests/round4_test.py settings   # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r4-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok, detail: str = ""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}", flush=True)


def run(coro):
    return asyncio.run(coro)


GROUPS = {}


def group(fn):
    GROUPS[fn.__name__] = fn
    return fn


# ---------------------------------------------------------------- 4.1 settings + auto-approve

class FakePhone:
    def __init__(self):
        self.applied = 0

    def apply_settings(self):
        self.applied += 1

    def info(self):
        return {"running": True}


class SettingsEngine:
    """Enough of the Engine for app_tools.change_setting / get_settings."""

    def __init__(self, confirm=True):
        self.settings = {"mute": False, "phone_enabled": False, "phone_lan": False, "full_access": False,
                         "auto_approve_helpers": False, "silence": 1.0, "allow": [], "cwd": "/tmp"}
        self.confirm, self.prompts, self.events = confirm, [], []
        self.phone = FakePhone()
        self.chat = {"id": "c1", "messages": [], "cwd": "/tmp"}

    def update_settings(self, changes):
        self.settings.update(changes)
        if any(k.startswith("phone_") for k in changes):
            self.phone.apply_settings()
        return self.settings

    def emit(self, ev):
        self.events.append(ev)

    async def _open_prompt(self, data):
        self.prompts.append(data)
        return self.confirm

    def extra_app_tools(self):
        return []


def app_tools_for(engine):
    import app_tools
    captured = {}
    real = app_tools.create_sdk_mcp_server
    app_tools.create_sdk_mcp_server = lambda name, tools: captured.setdefault("tools", tools)
    try:
        app_tools.build_app_server(engine)
    finally:
        app_tools.create_sdk_mcp_server = real
    return {t.name: t.handler for t in captured["tools"]}


@group
def settings():
    e = SettingsEngine()
    tools = app_tools_for(e)
    r = run(tools["change_setting"]({"name": "phone access", "value": "on"}))
    check("4.1 change_setting phone_enabled (alias 'phone access')", e.settings["phone_enabled"] is True
          and e.phone.applied == 1 and not e.prompts, r["content"][0]["text"][:80])
    r = run(tools["change_setting"]({"name": "auto_approve_helpers", "value": "true"}))
    check("4.1 change_setting auto_approve_helpers (no popup)", e.settings["auto_approve_helpers"] is True
          and not e.prompts)
    e2 = SettingsEngine(confirm=False)
    t2 = app_tools_for(e2)
    run(t2["change_setting"]({"name": "phone_lan", "value": "true"}))
    check("4.1 phone_lan on needs the popup (denied -> stays off)", e2.settings["phone_lan"] is False
          and len(e2.prompts) == 1 and e2.prompts[0]["tool"] == "phone_lan")
    run(t2["change_setting"]({"name": "full_access", "value": "yes"}))
    check("4.1 full_access on needs the popup (denied -> stays off)", e2.settings["full_access"] is False
          and len(e2.prompts) == 2)
    run(tools["change_setting"]({"name": "phone_lan", "value": "true"}))
    check("4.1 phone_lan on, confirmed", e.settings["phone_lan"] is True and len(e.prompts) == 1)
    n = len(e.prompts)
    run(tools["change_setting"]({"name": "phone_lan", "value": "false"}))
    check("4.1 turning phone_lan off needs no popup", e.settings["phone_lan"] is False and len(e.prompts) == n)
    r = run(tools["change_setting"]({"name": "nonsense", "value": "1"}))
    check("4.1 unknown setting is an error", r.get("is_error"))
    txt = run(tools["get_settings"]({}))["content"][0]["text"]
    check("4.1 get_settings lists the new settings", all(k in txt for k in
          ("phone_enabled", "phone_lan", "auto_approve_helpers", "full_access")))

    # the real Engine restarts the phone server on phone_* changes
    from engine import Engine, DEFAULT_SETTINGS
    check("4.1 auto_approve_helpers defaults off", DEFAULT_SETTINGS.get("auto_approve_helpers") is False)
    eng = Engine(lambda ev: None)
    eng.phone = FakePhone()
    eng.busy = True                     # don't rebuild a Claude session in this test
    eng.update_settings({"phone_enabled": False})
    eng.update_settings({"mute": True})
    check("4.1 Engine.update_settings applies phone_* to the phone server", eng.phone.applied == 1)

    import setup_wizard
    check("4.1 wizard defaults include auto_approve_helpers (off)",
          setup_wizard.RECOMMENDED.get("auto_approve_helpers") is False
          and "auto_approve_helpers" in setup_wizard.FINISH_KEYS)
    import web_server
    check("4.1 the phone can't change auto_approve_helpers",
          "auto_approve_helpers".startswith(web_server.PROTECTED_KEYS))


class HubEngine:
    """Enough of the Engine for AgentHub._spawn."""

    def __init__(self, settings=None, answer=True):
        self.settings = {"max_agent_depth": 3, "max_agents": 6, "auto_approve_helpers": False,
                         **(settings or {})}
        self.chat = {"cwd": str(DATA), "id": "c1"}
        self.prompts, self.events, self.background, self.answer = [], [], [], answer

    def emit(self, ev):
        self.events.append(ev)

    async def _open_prompt(self, data):
        self.prompts.append(data)
        return self.answer

    def send_background(self, text, notify=False):
        self.background.append((text, notify))


def _hub(settings=None, answer=True):
    import orchestrator
    eng = HubEngine(settings, answer)
    hub = orchestrator.AgentHub(eng)
    started = []

    async def fake_start(a):
        started.append(a.id)
    hub._start = fake_start
    return hub, eng, started


@group
def auto_approve():
    async def go(settings):
        hub, eng, started = _hub(settings)
        r = await hub._spawn("root", "calc", "2+2", "quick check")
        await asyncio.sleep(0.05)
        return hub, eng, started, r
    hub, eng, started, r = run(go({"auto_approve_helpers": True}))
    a = next(iter(hub.agents.values()))
    check("4.1 auto-approve: no popup, helper started", not eng.prompts and started == [a.id]
          and a.status == "running", r["content"][0]["text"][:60])
    check("4.1 auto-approve is logged on the agent", any(m["kind"] == "note" and "Auto-approved" in m["text"]
                                                        for m in a.messages))
    check("4.1 auto-approved helper is in the tree", any(x["id"] == a.id for x in hub.tree()))
    hub, eng, started, r = run(go({}))
    check("4.1 setting off: the popup is shown", len(eng.prompts) == 1 and eng.prompts[0]["tool"] == "spawn_agent")


# ---------------------------------------------------------------- 4.2 notify when done, asked later

@group
def notify():
    async def go():
        hub, eng, started = _hub({"auto_approve_helpers": True})
        await hub._spawn("root", "coder", "write code", "long job")
        a = hub._find("coder", hub.agents.values())
        await hub._spawn(a.id, "sub", "sub job", "split")
        sub = hub._find("sub", hub.agents.values())
        tools = {t.name: t.handler for t in hub.root_tools()}
        r1 = await tools["notify_when_done"]({"agent": "coder"})
        flag = a.notify
        await hub._report(a, "[agent coder finished] all done")
        a.notify = False
        r2 = await tools["notify_when_done"]({"agent": "sub"})
        a.status, a.result = "done", "the answer is 42"
        r3 = await tools["notify_when_done"]({"agent": "coder"})
        r4 = await tools["notify_when_done"]({"agent": "nobody"})
        helper_tools = {t.name for t in hub._make_tools(a.id)}
        return hub, eng, a, sub, flag, r1, r2, r3, r4, helper_tools
    hub, eng, a, sub, flag, r1, r2, r3, r4, helper_tools = run(go())
    check("4.2 notify_when_done flips the flag on a running helper", flag is True, r1["content"][0]["text"][:70])
    check("4.2 its result is then a spoken (notify) turn", eng.background and eng.background[0][1] is True
          and "tell them the result out loud" in eng.background[0][0])
    check("4.2 for a sub-helper the top-level parent is flagged", a.notify is True and "helper of 'coder'"
          in r2["content"][0]["text"])
    check("4.2 already finished: the result comes back to tell now", "the answer is 42" in r3["content"][0]["text"])
    check("4.2 unknown agent is an error", r4.get("is_error"))
    check("4.2 only the orchestrator has the tool", "notify_when_done" not in helper_tools)
    tpl = (ROOT / "workspace-template" / "CLAUDE.md").read_text()
    skills = "".join((ROOT / "workspace-template" / ".claude" / "skills" / n / "SKILL.md").read_text()
                     for n in ("delegate-task", "status-report"))
    check("4.2 template CLAUDE.md and both skills mention notify_when_done",
          "mcp__app__notify_when_done" in tpl and skills.count("mcp__app__notify_when_done") == 2)


# ---------------------------------------------------------------- main

def main():
    want = [a for a in sys.argv[1:] if not a.startswith("-")] or list(GROUPS)
    for name in want:
        try:
            GROUPS[name]()
        except Exception as e:
            traceback.print_exc()
            check(f"{name} crashed", False, str(e))
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    main()
