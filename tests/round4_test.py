"""Round 4 offline checks (no Claude, no mic, no audio, throwaway data dirs).

  .venv/bin/python tests/round4_test.py            # every group
  .venv/bin/python tests/round4_test.py settings   # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import json
import os
import re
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
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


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
    check("4.1 the phone may change every setting, auto_approve_helpers too (11.1a, the user's decision)",
          "/rpc" in web_server.PHONE_ROUTES and "update_settings" not in web_server.RPC_DENY
          and not hasattr(web_server, "PROTECTED_KEYS"))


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


# ---------------------------------------------------------------- 4.4 usage limits

def loop_engine(settings=None):
    """A real Engine with its loop running in a thread, but no models, mic or Claude session."""
    import threading
    from engine import Engine
    events = []
    eng = Engine(events.append)
    eng.settings.update({"mute": True, **(settings or {})})
    eng.turns = None

    def runner():
        asyncio.set_event_loop(eng.loop)
        eng.turns = asyncio.Queue()
        eng.client_lock = asyncio.Lock()
        eng.turn_idle = asyncio.Event()
        eng.turn_idle.set()
        eng.loop.run_forever()
    threading.Thread(target=runner, daemon=True).start()
    while eng.turns is None:
        time.sleep(0.01)
    eng.loop_thread = None
    return eng, events


def on_loop(eng, fn, *a):
    async def go():
        r = fn(*a)
        if asyncio.iscoroutine(r):
            r = await r
        return r
    return asyncio.run_coroutine_threadsafe(go(), eng.loop).result(10)


@group
def limits():
    import usage
    from datetime import datetime
    now = datetime(2026, 11, 29, 16, 0).timestamp()          # local 4pm
    r = usage.parse_reset("You've hit your 5-hour limit · resets 7:30pm", now)
    check("4.4 parse_reset: 'resets 7:30pm' -> today 19:30", datetime.fromtimestamp(r).strftime("%H:%M %d") == "19:30 29")
    r = usage.parse_reset("resets 9am", now)
    check("4.4 parse_reset: an earlier time means tomorrow", datetime.fromtimestamp(r).strftime("%H:%M %d") == "09:00 30")
    r = usage.parse_reset("You've hit your 5-hour limit · resets 7:30pm (Europe/London)", now)
    from zoneinfo import ZoneInfo
    check("4.4 parse_reset honours the time zone in brackets",
          datetime.fromtimestamp(r, ZoneInfo("Europe/London")).strftime("%H:%M") == "19:30")
    check("4.4 fmt_time", usage.fmt_time(datetime(2026, 11, 29, 19, 30).timestamp(), now) == "7:30pm"
          and usage.fmt_time(datetime(2026, 11, 30, 9, 0).timestamp(), now) == "tomorrow 9am")
    check("4.4 is_limit_text", usage.is_limit_text("You've hit your 5-hour limit · resets 1am")
          and not usage.is_limit_text("all good"))

    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
    eng, events = loop_engine()
    sent = []
    eng.send_text = lambda text, via="text", audio=None: sent.append((text, via))
    eng.last_query = ("find the three biggest files", "user")
    eng.busy, eng.turn_mode = True, "user"
    lim = "You've hit your 5-hour limit · resets 7:30pm"
    on_loop(eng, eng._handle, AssistantMessage(content=[TextBlock(text=lim)], model="<synthetic>", error="rate_limit"))
    on_loop(eng, eng._handle, ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True,
                                            num_turns=1, session_id="s1", total_cost_usd=0, usage={}, result=lim))
    msgs = eng.chat["messages"]
    notes = [m for m in msgs if m.get("role") == "app"]
    check("4.4 orchestrator limit: a visible chat note with the reset time", notes and notes[0]["kind"] == "limit"
          and notes[0]["text"].startswith("Orchestrator paused: usage limit, resets ") and not notes[0].get("hidden"),
          notes and notes[0]["text"])
    check("4.4 the raw limit message isn't shown as a reply", not any(m.get("role") == "assistant" and "hit your"
                                                                       in m.get("text", "") for m in msgs))
    check("4.4 orchestrator is marked paused with the cut-off request", eng.orch_paused
          and eng.orch_paused["query"] == "find the three biggest files")
    reset = eng.orch_paused["reset"]
    on_loop(eng, eng._usage_tick, reset + 10)
    check("4.4 nothing happens before reset + the delay", not eng.prompts and eng.orch_paused)
    on_loop(eng, eng._usage_tick, reset + __import__("engine").USAGE_RESUME_DELAY + 1)   # 8.3: ~3 minutes after
    time.sleep(0.2)
    pr = [p["data"] for p in eng.prompts.values()]
    check("4.4 auto-resume off: 'Usage limit has reset. Resume Orchestrator?' with a Resume button",
          pr and pr[0]["kind"] == "confirm" and pr[0]["yes"] == "Resume" and "Resume Orchestrator?" in pr[0]["detail"]
          and any("Resume Orchestrator?" in m["text"] for m in eng.chat["messages"] if m.get("role") == "app"))
    on_loop(eng, eng._answer_prompt_by_voice, "yes resume it")
    time.sleep(0.3)
    check("4.4 answered by voice: the orchestrator carries on (spoken, trigger hidden)",
          not eng.orch_paused and sent and sent[-1][1] == "agent" and "find the three biggest files" in sent[-1][0])
    on_loop(eng, eng._usage_tick, reset + 999)
    check("4.4 it asks only once", len(eng.prompts) == 0)

    eng2, _ = loop_engine({"auto_resume_after_limit": True})
    sent2 = []
    eng2.send_text = lambda text, via="text", audio=None: sent2.append((text, via))
    eng2.last_query = ("x", "background")
    on_loop(eng2, eng2._orchestrator_paused, {"text": lim, "reset": time.time() - 300})
    on_loop(eng2, eng2._usage_tick)
    check("4.4 auto-resume on: resumes by itself, no popup, a note says so", not eng2.prompts and sent2
          and sent2[0][1] == "background" and any("Resuming Orchestrator" in m["text"] for m in eng2.chat["messages"]))
    eng.busy, eng.turn_mode = True, "background"
    on_loop(eng, eng.note, "a note in a background turn")
    check("4.4 notes stay visible during silent background turns", not eng.chat["messages"][-1].get("hidden"))
    tools = app_tools_for(SettingsEngine())
    check("4.4 change_setting knows auto_resume_after_limit", "auto_resume_after_limit" in
          run(tools["get_settings"]({}))["content"][0]["text"])


# ---------------------------------------------------------------- 4.5 usage-window warm-up

@group
def warmup():
    import usage
    w = usage.UsageWindow(DATA / "uw-test.json")
    t0 = 1_800_000_000.0
    check("4.5 no window at first", not w.active(t0) and w.public(t0)["active"] is False)
    w.on_activity(t0)
    check("4.5 first activity starts a 5-hour window", w.active(t0 + 10) and w.state["reset"] == t0 + usage.WINDOW_S)
    w.on_activity(t0 + 60)
    check("4.5 later activity in the window doesn't move it", w.state["start"] == t0)
    w.on_rate_limit({"resets_at": t0 + 4000, "rate_limit_type": "five_hour", "status": "allowed"})
    check("4.5 Claude's resetsAt wins", w.state["reset"] == t0 + 4000 and w.state["source"] == "claude"
          and w.state["start"] == t0 + 4000 - usage.WINDOW_S)
    w.on_rate_limit({"resets_at": t0 + 99999, "rate_limit_type": "seven_day"})
    check("4.5 weekly events are ignored for the 5-hour window", w.state["reset"] == t0 + 4000)
    check("4.5 saved to disk", json.loads((DATA / "uw-test.json").read_text())["reset"] == t0 + 4000)

    eng, events = loop_engine({"usage_warmup": True})
    eng.usage_window = usage.UsageWindow(DATA / "uw-eng.json")
    calls = []

    async def fake_query():
        calls.append(time.time())
        return {"status": "allowed", "resets_at": time.time() + 3 * 3600, "rate_limit_type": "five_hour"}
    eng._warmup_query = fake_query
    on_loop(eng, eng._usage_tick)
    check("4.5 at launch with no active window: one warm-up", len(calls) == 1 and eng.usage_window.active()
          and eng.usage_window.state.get("warmed_at"))
    check("4.5 the Usage panel gets the window", any(e.get("type") == "usage_window" and e["window"]["active"]
                                                    for e in events))
    on_loop(eng, eng._usage_tick)
    check("4.5 no warm-up while a window is active", len(calls) == 1)
    reset = eng.usage_window.state["reset"]
    on_loop(eng, eng._usage_tick, reset + 5)
    check("4.5 not on the dot of the reset", len(calls) == 1)
    eng._warmup_tried = 0
    on_loop(eng, eng._usage_tick, reset + 31)
    check("4.5 just after a reset while the app is open: warm-up again", len(calls) == 2)
    eng.usage_window.state["reset"] = time.time() - 100
    on_loop(eng, eng._usage_tick)
    check("4.5 at most one try per 10 minutes", len(calls) == 2)
    eng.settings["usage_warmup"] = False
    eng._warmup_tried = 0
    on_loop(eng, eng._usage_tick)
    check("4.5 setting off: never", len(calls) == 2)
    from engine import DEFAULT_SETTINGS, WARMUP_MODEL
    check("4.5 off by default; cheapest model", DEFAULT_SETTINGS["usage_warmup"] is False and "haiku" in WARMUP_MODEL)
    check("4.5 snapshot carries the window", "usage_window" in eng.snapshot())

    # 11.1b: a failing warm-up logs one line (no traceback), backs off, and says "sign in" for a login error
    import contextlib
    import io
    eng.settings["usage_warmup"] = True
    eng.usage_window.state["reset"] = time.time() - 100
    eng._warmup_tried = 0

    async def failing():
        calls.append(time.time())
        raise RuntimeError("Failed to authenticate: this login reached its time limit. Run `claude auth login`")
    eng._warmup_query = failing
    events.clear()
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        on_loop(eng, eng._usage_tick)
    out = err.getvalue()
    check("11.1b failed warm-up: one timestamped line, no traceback",
          out.count("\n") == 1 and "usage warm-up failed (Claude login expired)" in out and "Traceback" not in out
          and re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", out), out)
    check("11.1b login error: the UI gets warm_error=signin",
          any(e.get("type") == "usage_window" and e["window"].get("warm_error") == "signin" for e in events))
    n = len(calls)
    eng._warmup_tried = time.time() - 700
    on_loop(eng, eng._usage_tick)
    check("11.1b after 1 failure the next try comes 10 min later", len(calls) == n + 1)
    eng._warmup_tried = time.time() - 700
    with contextlib.redirect_stderr(io.StringIO()):
        on_loop(eng, eng._usage_tick)
    check("11.1b after 2 failures the wait is 20 min (11 min later: no try)", len(calls) == n + 1 and eng._warmup_wait == 1200)
    eng._warmup_query = fake_query
    eng._warmup_tried = 0
    on_loop(eng, eng._usage_tick)
    check("11.1b a success clears the sign-in note and the back-off",
          "warm_error" not in eng.usage_window.state and eng._warmup_wait == 600
          and eng.usage_window.public().get("warm_error") is None)


# ---------------------------------------------------------------- 4.7 schedules

@group
def schedules():
    import schedules as sc
    from datetime import datetime
    fri = datetime(2026, 11, 27, 18, 0).timestamp()        # a Friday, 6pm local
    nxt = sc.Cron("0 9 * * 1-5").next_after(fri)
    check("4.7 cron: weekdays at 9 from Friday evening -> Monday 9:00",
          datetime.fromtimestamp(nxt).strftime("%a %H:%M %d") == "Mon 09:00 30")
    check("4.7 cron: */15", datetime.fromtimestamp(sc.Cron("*/15 * * * *").next_after(fri)).strftime("%H:%M") == "18:15")
    check("4.7 cron: day names and months", datetime.fromtimestamp(sc.Cron("30 8 * dec sun").next_after(fri)).strftime("%a %d %H:%M") == "Sun 06 08:30")
    check("4.7 cron: 1st of the month", datetime.fromtimestamp(sc.Cron("0 12 1 * *").next_after(fri)).strftime("%d %b") == "01 Dec")
    bad = 0
    for e in ("61 * * * *", "* * *", "x y z w v"):
        try:
            sc.Cron(e)
        except ValueError:
            bad += 1
    check("4.7 cron: bad expressions are refused", bad == 3)
    check("4.7 describe_cron", sc.describe_cron("0 9 * * 1-5") == "weekdays at 9am"
          and sc.describe_cron("30 18 * * *") == "every day at 6:30pm" and sc.describe_cron("0 9 * * 1") == "every Monday at 9am",
          sc.describe_cron("0 9 * * 1-5"))
    check("4.7 parse_at ISO local", datetime.fromtimestamp(sc.parse_at("2026-11-29T17:00", fri)).strftime("%d %H:%M") == "29 17:00")

    path = DATA / "sched-test.json"
    st = sc.Schedules(path)
    r = st.add("reminder", "call Sam", at="2026-11-27T19:00", now=fri)
    t = st.add("task", "check my inbox", cron="0 9 * * 1-5", notify=True, name="inbox", now=fri)
    m = st.add("reminder", "stretch", in_minutes=30, now=fri)
    check("4.7 add: one-shot, recurring and relative", r["next"] == datetime(2026, 11, 27, 19).timestamp()
          and t["next"] == nxt and m["next"] == fri + 1800)
    try:
        st.add("reminder", "too late", at="2026-11-27T10:00", now=fri)
        past = False
    except ValueError:
        past = True
    check("4.7 a time in the past is refused", past)
    check("4.7 stored and loaded again (survives restarts)", len(sc.Schedules(path).items) == 3)
    due = st.due(fri + 3600 + 1)
    check("4.7 due", [i["id"] for i in due] == [r["id"], m["id"]])
    st.advance(r, fri + 3601)
    check("4.7 a one-shot is done after it runs", r["done"] and r["next"] is None and r["runs"] == 1)
    st.advance(t, nxt + 5)
    check("4.7 a recurring one moves to its next time", datetime.fromtimestamp(t["next"]).strftime("%a %H:%M") == "Tue 09:00")
    st.set_paused("inbox", True)
    check("4.7 pause (found by name) keeps it out of due", t["paused"] and t not in st.due(t["next"] + 10))
    st.set_paused(t["id"], False, now=t["next"] + 86400 * 2)
    check("4.7 resume skips the runs that passed while paused", t["next"] > t["last"] + 86400 * 2)
    st.update("stretch", {"text": "stand up and stretch", "in_minutes": 5}, now=fri)
    check("4.7 edit text and time", m["text"] == "stand up and stretch" and m["next"] == fri + 300)
    check("4.7 missed = due well before now", [i["id"] for i in st.missed(fri + 300 + 500)] == [m["id"]])
    st.remove("stand up")
    check("4.7 delete", all(i["id"] != m["id"] for i in st.items))

    # engine: due reminders and tasks, missed ones at launch, app tools
    eng, events = loop_engine({"auto_approve_helpers": False})
    eng.schedules = sc.Schedules(DATA / "sched-eng.json")
    spawned = []

    async def fake_spawn(caller, name, task, why, agent_type=None, notify=False, approved=False):
        spawned.append((name, task, agent_type, notify, approved))
    eng.hub._spawn = fake_spawn
    tools = app_tools_for(eng)
    r1 = run(tools["schedule_reminder"]({"text": "drink water", "in_minutes": 1}))
    r2 = run(tools["schedule_task"]({"task": "summarise the news", "cron": "0 8 * * *", "name": "news", "notify": True}))
    check("4.7 app tools schedule a reminder and a task", not r1.get("is_error") and not r2.get("is_error")
          and len(eng.schedules.items) == 2, r1["content"][0]["text"][:90])
    lst = run(tools["list_schedules"]({}))["content"][0]["text"]
    check("4.7 list_schedules shows both and the current time", "drink water" in lst and "every day at 8am" in lst
          and "Current local time" in lst)
    run(tools["pause_schedule"]({"schedule": "news", "paused": True}))
    check("4.7 pause_schedule", eng.schedules.get("news")["paused"])
    run(tools["pause_schedule"]({"schedule": "news", "paused": False}))
    rem = eng.schedules.get("drink water")
    on_loop(eng, eng._schedule_tick, rem["next"] + 1)
    notes = [m for m in eng.chat["messages"] if m.get("role") == "app" and m.get("kind") == "reminder"]
    check("4.7 a due reminder becomes a chat note", notes and notes[-1]["text"] == "Reminder: drink water")
    news = eng.schedules.get("news")
    on_loop(eng, eng._schedule_tick, news["next"] + 1)
    time.sleep(0.2)
    check("4.7 a due task spawns a helper (popup unless auto-approve; notify kept)", spawned
          and spawned[-1][:2] == ("news", "summarise the news") and spawned[-1][3] is True and spawned[-1][4] is False)
    check("4.7 the Schedules tab gets updates", any(e.get("type") == "schedules" for e in events))
    r3 = run(tools["cancel_schedule"]({"schedule": "news"}))
    check("4.7 cancel_schedule", not r3.get("is_error") and not eng.schedules.get("news"))

    eng2, _ = loop_engine()
    eng2.schedules = sc.Schedules(DATA / "sched-missed.json")
    old = time.time() - 3600
    eng2.schedules.add("reminder", "old reminder", in_minutes=0, now=old)
    eng2.schedules.add("task", "old task", cron="*/30 * * * *", name="sweeper", now=old - 1800)
    spawned2 = []

    async def fake_spawn2(caller, name, task, why, agent_type=None, notify=False, approved=False):
        spawned2.append(name)
    eng2.hub._spawn = fake_spawn2
    on_loop(eng2, eng2._schedule_missed)
    time.sleep(0.2)
    notes = [m["text"] for m in eng2.chat["messages"] if m.get("role") == "app"]
    pr = [p["data"] for p in eng2.prompts.values()]
    check("4.7 missed reminder at launch: a note", any(n.startswith("Missed reminder") and "old reminder" in n for n in notes))
    check("4.7 missed task at launch: 'Run missed <task>?' popup (Run / Skip)", pr and pr[0]["kind"] == "confirm"
          and pr[0]["detail"].startswith("Run missed sweeper?") and pr[0]["yes"] == "Run" and pr[0]["no"] == "Skip")
    check("4.7 the recurring missed task moves on to its next time", eng2.schedules.get("sweeper")["next"] > time.time())
    eng2.answer_prompt(pr[0]["id"], True)
    time.sleep(0.3)
    check("4.7 answered Run: the missed task runs", spawned2 == ["sweeper"])
    import web_server
    check("4.7 schedules can be managed from the phone too (11.1a)",
          not {"sched_list", "sched_pause", "sched_update", "sched_delete"} & web_server.RPC_DENY)


# ---------------------------------------------------------------- 4.8 phone PWA

@group
def pwa():
    import web_server
    from starlette.testclient import TestClient

    class Eng:
        settings = {"phone_token": "tok123", "phone_enabled": True}
        sink_file = None
    srv = web_server.PhoneServer(object(), Eng())
    c = TestClient(srv.app())
    page = c.get("/?token=tok123")
    m = c.get("/manifest.webmanifest").json()
    check("4.8 PWA manifest: standalone, start URL with the token, theme colour, icons",
          m["display"] == "standalone" and m["start_url"] == "/?token=tok123" and m["theme_color"]
          and any(i["sizes"] == "512x512" for i in m["icons"]) and any(i["sizes"] == "192x192" for i in m["icons"]), m)
    html = page.text
    check("4.8 the phone page links the manifest and icon and is home-screen capable",
          page.status_code == 200 and 'rel="manifest"' in html and "apple-touch-icon" in html
          and "apple-mobile-web-app-capable" in html and "viewport-fit=cover" in html)
    sw = c.get("/sw.js")
    check("4.8 (2026-12) no service worker: an old one is replaced by one that unregisters itself",
          sw.status_code == 200 and "unregister()" in sw.text and "fetch" not in sw.text)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("4.8 phone layout is scoped to html.phone (desktop rules untouched)", "html.phone" in ui and "window.__PHONE" in ui)


# ---------------------------------------------------------------- 4.10 rename + migration

@group
def rename():
    import paths
    check("4.10 identity: CVA Dev from source, full name, window title, bundle id",
          paths.APP_NAME == "CVA Dev" and paths.FULL_NAME == "Claude Code Voice Agent"
          and paths.WINDOW_TITLE == "CVA Dev – Claude Code Voice Agent" and paths.BUNDLE_ID == "local.cva-dev"
          and paths.LEGACY_NAME == "Voice Agent Dev" and paths.LOG_FILE.name == "CVA Dev.log")
    check("4.10 the no-argument migration does nothing while VOICE_AGENT_DATA_DIR is set (tests)",
          paths.migrate_legacy_data().startswith("skipped"))
    base = Path(tempfile.mkdtemp(prefix="cva-migrate-"))
    old, new = base / "Voice Agent Dev", base / "CVA Dev"
    (old / "chats").mkdir(parents=True)
    (old / "recordings" / "c1").mkdir(parents=True)
    (old / "settings.json").write_text(json.dumps({"setup_completed": True, "cwd": "/tmp", "barge_in": True}))
    (old / "vocabulary.json").write_text(json.dumps({"cloud": "Claude"}))
    (old / "chats" / "c1.json").write_text(json.dumps({"id": "c1", "messages": [{"role": "user", "text": "hi"}]}))
    (old / "recordings" / "c1" / "a.flac").write_bytes(b"fLaC" + b"\0" * 100)
    before = sorted(str(p.relative_to(old)) for p in old.rglob("*"))
    r = paths.migrate_legacy_data(new, old)
    after_old = sorted(str(p.relative_to(old)) for p in old.rglob("*"))
    copied = sorted(str(p.relative_to(new)) for p in new.rglob("*")) if new.exists() else []
    check("4.10 migration copies the old data dir to the new one", r == "copied" and copied == before, r)
    check("4.10 settings (setup_completed kept), chats, vocabulary and recordings carry across",
          json.loads((new / "settings.json").read_text())["setup_completed"] is True
          and (new / "chats" / "c1.json").exists() and (new / "vocabulary.json").exists()
          and (new / "recordings" / "c1" / "a.flac").read_bytes().startswith(b"fLaC"))
    check("4.10 the old data dir is left exactly as it was (copied, never moved)", after_old == before
          and (old / "settings.json").exists())
    check("4.10 no half-copy folder is left behind", not (base / "CVA Dev.migrating").exists())
    (new / "settings.json").write_text(json.dumps({"setup_completed": True, "changed": 1}))
    r2 = paths.migrate_legacy_data(new, old)
    check("4.10 once the new dir exists it's never touched again", r2.startswith("skipped")
          and json.loads((new / "settings.json").read_text()).get("changed") == 1)
    r3 = paths.migrate_legacy_data(base / "CVA", base / "Voice Agent")
    check("4.10 fresh install (no old dir): nothing to do", r3 == "skipped: no old data dir" and not (base / "CVA").exists())
    # the wizard should not run for a migrated install
    from setup_wizard import setup_done_by_migration
    saved = json.loads((old / "settings.json").read_text())
    check("4.10 a migrated install keeps setup_completed (no wizard)", saved.get("setup_completed") is True
          and not setup_done_by_migration(saved))
    sh = (ROOT / "build_app.sh").read_text()
    rel = (ROOT / "build_release.sh").read_text()
    check("4.10 build scripts output CVA Dev.app / CVA.app / CVA.dmg with the new bundle ids",
          'NAME="CVA Dev"' in sh and 'BUNDLE_ID="local.cva-dev"' in sh and 'NAME="CVA"' in rel
          and 'BUNDLE_ID="local.cva"' in rel and 'DMG="$DIST/$NAME.dmg"' in rel)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    wiz = (ROOT / "app" / "ui" / "wizard.js").read_text()
    check("4.10 window title, brand and wizard welcome", "<title>CVA – Claude Code Voice Agent</title>" in ui
          and ">CVA</span>" in ui and "Welcome to CVA" in wiz and "Claude Code Voice Agent" in wiz)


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
