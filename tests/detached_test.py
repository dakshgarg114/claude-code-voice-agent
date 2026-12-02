"""4.3: helpers run detached (app/agent_runner.py) and survive app restarts. Offline: the runners are
real processes, but Claude is tests/fake_claude.py (no network, no cost). Throwaway data dir.

  .venv/bin/python tests/detached_test.py [basic restart finished interrupted perm hub sub bgsub limit stop archive]

An "app" here is a FakeEngine with its own asyncio loop thread and an AgentHub; quitting the app is
hub.detach_all() (runners keep going), restarting is a new FakeEngine + hub.restore() on the same dir.
"""

import asyncio
import json
import os
import signal
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-detached-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["CVA_FAKE_CLAUDE"] = str(ROOT / "tests")
os.environ["CVA_RUNNER_IDLE_EXIT"] = "2"
os.environ["CVA_RUNNER_WAIT_APP"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

import orchestrator  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:160]) if detail else ''}", flush=True)


class FakeEngine:
    def __init__(self, agents_dir, answer=True, settings=None):
        self.agents_dir = agents_dir
        self.settings = {"max_agent_depth": 3, "max_agents": 6, "auto_approve_helpers": True,
                         "full_access": False, "allow": [], "model": None, **(settings or {})}
        self.chat = {"cwd": str(DATA), "id": "c1"}
        self.answer = answer
        self.events, self.background, self.prompts_seen = [], [], []
        self.prompts = {}
        self.rate_limits = []
        self.notes = []
        self.loop = asyncio.new_event_loop()
        self.loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.loop_thread.start()
        self.hub = orchestrator.AgentHub(self)

    def call(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def emit(self, ev):
        self.events.append(ev)

    def send_background(self, text, notify=False):
        self.background.append((text, notify))

    def on_rate_limit(self, info, who):
        self.rate_limits.append((who, info))

    def limit_note(self, name, limit, speak=False):
        self.notes.append((name, limit, speak))

    async def _open_prompt(self, data):
        self.prompts_seen.append(data)
        fut = self.loop.create_future()
        pid = data.get("id") or str(len(self.prompts_seen))
        self.prompts[pid] = fut
        ans = self.answer(data) if callable(self.answer) else self.answer
        if ans != "wait":
            self.loop.call_later(0.05, lambda: fut.done() or fut.set_result(ans))
        try:
            return await fut
        finally:
            self.prompts.pop(pid, None)

    def _resolve_prompt(self, pid, answer):
        f = self.prompts.get(pid)
        if f and not f.done():
            f.set_result(answer)

    async def _can_use_tool(self, name, tool_input, ctx):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        ok = await self._open_prompt({"kind": "permission", "tool": name})
        return PermissionResultAllow() if ok is True else PermissionResultDeny(message="The user said no.")

    def stop(self):
        try:
            self.call(self.hub.detach_all(), 10)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def wait(pred, timeout=20, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def spawn(eng, task, name="helper"):
    r = eng.call(eng.hub._spawn("root", name, task, "test"))
    a = eng.hub._find(name, eng.hub.agents.values())
    return a, r


def runner_pid(eng, a):
    st = orchestrator._read_json(eng.hub._adir(a) / "runner.json") or {}
    return st.get("pid")


def alive(pid):
    if not pid:
        return False
    try:
        os.waitpid(int(pid), os.WNOHANG)      # reap it if this test process started it (zombie)
    except (ChildProcessError, OSError):
        pass
    return orchestrator._pid_alive(pid)


def new_dir(name):
    d = DATA / name
    d.mkdir()
    return d


GROUPS = {}


def group(fn):
    GROUPS[fn.__name__] = fn
    return fn


@group
def basic():
    eng = FakeEngine(new_dir("basic"))
    a, r = spawn(eng, "say hello")
    ok = wait(lambda: a.status == "done")
    check("4.3 a helper runs in a detached runner and finishes", ok, a.result)
    check("4.3 its result reaches the orchestrator silently", eng.background and "say hello" in eng.background[0][0]
          and eng.background[0][1] is False)
    d = eng.hub._adir(a)
    meta = json.loads((d / "agent.json").read_text())
    check("4.3 state + transcript + session id are on disk", meta["status"] == "done" and meta["session_id"]
          and (d / "log.jsonl").read_text().count("\n") >= 2, meta.get("session_id"))
    pid = runner_pid(eng, a)
    check("4.3 the finished helper's runner exits", wait(lambda: not alive(pid), 10), pid)
    eng.call(eng.hub._deliver(a, "and again", orchestrator.USER, shown="and again"))
    check("4.3 a later message resumes the session in a new runner",
          wait(lambda: any(m["kind"] == "user_reply" and "resumed" in m["text"] for m in a.messages)),
          [m["text"] for m in a.messages if m["kind"] == "user_reply"])
    eng.stop()


@group
def restart():
    d = new_dir("restart")
    eng = FakeEngine(d)
    a, _ = spawn(eng, "SLEEP:4 long job")
    wait(lambda: runner_pid(eng, a))
    pid = runner_pid(eng, a)
    eng.stop()                                       # the app quits
    time.sleep(0.5)
    check("4.3 the runner keeps going after the app quits", alive(pid), pid)
    eng2 = FakeEngine(d)                             # the app starts again
    eng2.call(eng2.hub.restore())
    b = eng2.hub.agents.get(a.id)
    check("4.3 restart: the helper is back in the tree, still running", b and b.status == "running" and b.link)
    check("4.3 restart: the new app reconnects to the runner's socket", wait(lambda: b.writer is not None, 3))
    ok = wait(lambda: b.status == "done", 15)
    check("4.3 restart: reattached and its result arrived", ok and eng2.background and "long job" in b.result, b.result)
    check("4.3 restart: no popup for a helper that kept running", not eng2.prompts_seen)
    eng2.stop()


@group
def finished():
    d = new_dir("finished")
    eng = FakeEngine(d)
    a, _ = spawn(eng, "SLEEP:1 quick job")
    wait(lambda: runner_pid(eng, a))
    pid = runner_pid(eng, a)
    eng.stop()
    check("4.3 finished while the app was down: runner finished and exited", wait(lambda: not alive(pid), 15))
    eng2 = FakeEngine(d)
    eng2.call(eng2.hub.restore())
    b = eng2.hub.agents.get(a.id)
    ok = wait(lambda: b.status == "done")
    check("4.3 its result is picked up on the next launch and reported", ok and eng2.background
          and "quick job" in eng2.background[0][0], b and b.result)
    eng2.stop()


@group
def interrupted():
    d = new_dir("interrupted")
    eng = FakeEngine(d)
    a, _ = spawn(eng, "first part", name="worker")
    k, _ = spawn(eng, "SLEEP:30 never mind", name="dropme")
    wait(lambda: a.status == "done")
    sid = a.session_id
    eng.call(eng.hub._deliver(a, "SLEEP:30 second part", "root"))
    wait(lambda: a.status == "running" and runner_pid(eng, a) and a.run_id)
    time.sleep(0.6)
    pids = [runner_pid(eng, a), runner_pid(eng, k)]
    eng.stop()
    for pid in pids:                                  # the runners die while the app is closed
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except OSError:
            pass
    wait(lambda: not any(alive(p) for p in pids), 5)
    answers = {"worker": True, "dropme": False}
    eng2 = FakeEngine(d, answer=lambda p: answers.get(p.get("agent"), True) if p["kind"] == "confirm" else True)
    eng2.call(eng2.hub.restore())
    b, kb = eng2.hub.agents[a.id], eng2.hub.agents[k.id]
    confirms = [p for p in eng2.prompts_seen if p["kind"] == "confirm"]
    check("4.3 interrupted helpers are never resumed automatically: one popup each",
          len(confirms) == 2 and all(p["yes"] == "Continue" and p["no"] == "Discard" and "was interrupted"
                                     in p["detail"] for p in confirms), [p.get("title") for p in confirms])
    ok = wait(lambda: b.status == "done", 15)
    check("4.3 Continue resumes its session with a continue prompt", ok and sid in (b.result or "")
          and "restarted" in b.result, b.result)
    check("4.3 Discard stops it", wait(lambda: kb.status == "stopped") and "Discarded" in kb.activity)
    eng2.stop()


@group
def perm():
    eng = FakeEngine(new_dir("perm"), answer=True)
    a, _ = spawn(eng, "PERM:Bash")
    wait(lambda: a.status == "done")
    check("4.3 a permission request goes to the app (popup) and back", "allowed" in (a.result or "")
          and any(p["kind"] == "permission" and p["tool"] == "Bash" for p in eng.prompts_seen), a.result)
    eng.call(eng.hub._deliver(a, "SLEEP:1.5 PERM:Edit", "root"))
    wait(lambda: a.status == "running" and a.writer)
    eng.stop()                                        # nobody can approve now
    d = eng.hub._adir(a)
    ok = wait(lambda: "Edit" in (json.loads((d / "runner.json").read_text()).get("last_turn") or {}).get("result", ""), 15)
    lt = json.loads((d / "runner.json").read_text())["last_turn"]
    check("4.3 with the app closed, a permission request is refused (app closed)", ok and
          "denied" in lt["result"] and "closed" in lt["result"], lt["result"])


@group
def hub():
    eng = FakeEngine(new_dir("hub"))
    a, _ = spawn(eng, "HUB:list_agents")
    wait(lambda: a.status == "done")
    check("4.3 hub tools work from the detached runner", "hub:" in (a.result or "") and a.id in a.result, a.result)
    eng.stop()


@group
def sub():
    eng = FakeEngine(new_dir("sub"))
    a, _ = spawn(eng, "SUB")
    wait(lambda: a.status == "done")
    subs = [m for m in a.messages if m.get("sub")]
    check("4.3/4.6 internal sub-agent messages are logged with their parent tool id",
          any(m.get("sub_start") for m in a.messages) and len(subs) >= 3
          and any(m["kind"] == "sub_done" for m in subs), [m["kind"] for m in subs])
    check("4.3 the agent view's transcript leaves them out", not any(m.get("sub") for m in a.public()["messages"]))
    eng.stop()


@group
def bgsub():
    eng = FakeEngine(new_dir("bgsub"))
    a, _ = spawn(eng, "BGSUB")
    ok1 = wait(lambda: a.status == "idle" and "sub-agents" in a.activity, 10)
    check("4.3 a turn that left background sub-agents running waits for them", ok1, a.activity)
    ok2 = wait(lambda: a.status == "done", 10)
    check("4.3 ...and finishes when they're done", ok2 and "gold" in (a.result or ""), a.result)
    eng.stop()


@group
def limit():
    eng = FakeEngine(new_dir("limit"))
    a, _ = spawn(eng, "LIMIT")
    ok = wait(lambda: a.status == "paused", 10)
    check("4.3 a usage-limit stop pauses the helper (not a failure)", ok and a.paused
          and a.paused.get("reset"), a.paused)
    check("4.3 rate-limit events reach the engine", any(i.get("status") == "rejected" for _, i in eng.rate_limits))
    check("4.4 a chat note is posted for the paused helper (not spoken: notify is off)",
          eng.notes and eng.notes[0][0] == a.name and eng.notes[0][2] is False and "waiting for limit reset" in a.activity, a.activity)
    eng.call(eng.hub.resume_paused(a))
    ok = wait(lambda: a.status == "done", 10)
    check("4.4 resume_paused carries on in the same session", ok and "usage limit has reset" in (a.result or ""), a.result)
    eng.stop()


@group
def stop():
    eng = FakeEngine(new_dir("stop"))
    a, _ = spawn(eng, "SLEEP:30 forever")
    wait(lambda: runner_pid(eng, a) and a.writer)
    pid = runner_pid(eng, a)
    eng.hub.stop_from_ui(a.id)
    check("4.3 Stop ends the runner", wait(lambda: not alive(pid), 10) and a.status == "stopped")
    eng.stop()


@group
def archive():
    d = new_dir("archive")
    eng = FakeEngine(d)
    a, _ = spawn(eng, "SLEEP:30 x")
    wait(lambda: runner_pid(eng, a))
    pid = runner_pid(eng, a)
    eng.call(eng.hub.stop_all())                      # a new chat
    check("4.3 a new chat stops and archives the helpers", wait(lambda: not alive(pid), 10))
    eng.stop()
    eng2 = FakeEngine(d)
    eng2.call(eng2.hub.restore())
    check("4.3 archived helpers aren't restored; ids stay unique", not eng2.hub.agents and eng2.hub.counter >= 1)
    b, _ = spawn(eng2, "hello")
    check("4.3 next id after a restart", b.id != a.id, b.id)
    eng2.stop()


@group
def crash():
    """8.3: the CLI dies mid-turn: the helper is resumed with --resume (same session), max 3 times."""
    import orchestrator as orch
    eng = FakeEngine(new_dir("crash"))
    a, _ = spawn(eng, "CRASH once")
    ok = wait(lambda: a.status == "done", 40)
    check("8.3 a crashed helper is resumed in the same session and finishes", ok and a.retries == 0
          and (a.result or "").startswith("resumed fake-") and "retry 1 of 3" in (a.result or ""), (a.status, a.result))
    check("8.3 the crash and the restart are in its transcript",
          any("Restarting it (retry 1 of 3)" in (m.get("text") or "") for m in a.messages))
    b, _ = spawn(eng, "CRASHALWAYS", name="crashy")
    ok = wait(lambda: b.status == "error", 90)
    check("8.3 after 3 retries it fails (no endless loop)", ok and b.retries == orch.MAX_RETRIES
          and "after 3 retries" in (b.activity or "") + (b.result or ""), (b.status, b.retries, b.activity))
    eng.stop()


@group
def user_archive():
    """8.3: Archive / Unarchive / Archive all finished / Delete, persisted across a restart."""
    d = new_dir("user_archive")
    eng = FakeEngine(d)
    a, _ = spawn(eng, "hello", name="one")
    b, _ = spawn(eng, "SLEEP:30 busy", name="two")
    wait(lambda: a.status == "done", 10)
    check("8.3 a working helper can't be archived", not eng.hub.archive(b.id)["ok"])
    check("8.3 Archive a finished helper", eng.hub.archive(a.id)["ok"] and a.archived_at
          and eng.hub.tree()[0].get("archived_at"))
    eng.hub.archive(a.id, False)
    check("8.3 Unarchive", a.archived_at is None)
    r = eng.hub.archive_finished("c1")
    check("8.3 Archive all finished skips working ones", r["count"] == 1 and a.archived_at and not b.archived_at, r)
    eng.call(eng.hub._stop(b.id, "the user"))
    eng.stop()
    eng2 = FakeEngine(d)
    eng2.call(eng2.hub.restore())
    a2 = eng2.hub.agents.get(a.id)
    check("8.3 archived state survives a restart (still openable)", a2 and a2.archived_at
          and eng2.hub.detail(a.id) and eng2.hub.detail(a.id)["result"])
    check("8.3 Delete needs it archived first", not eng2.hub.delete(b.id)["ok"])
    check("8.3 Delete removes it and its folder", eng2.hub.delete(a.id)["ok"] and a.id not in eng2.hub.agents
          and not (d / a.id).exists())
    eng2.stop()


@group
def tree():
    d = new_dir("tree")
    eng = FakeEngine(d)
    p, _ = spawn(eng, "SLEEP:0.5 parent job", name="lead")
    wait(lambda: p.status == "running" and p.run_id)
    eng.call(eng.hub._spawn(p.id, "kid", "SLEEP:4 kid job", "split"))
    kid = eng.hub._find("kid", eng.hub.agents.values())
    ok = wait(lambda: p.status == "idle", 10)
    check("4.3 tree: the parent waits for its helper", ok and kid.status == "running", p.activity)
    eng.stop()
    eng2 = FakeEngine(d)
    eng2.call(eng2.hub.restore())
    p2, k2 = eng2.hub.agents.get(p.id), eng2.hub.agents.get(kid.id)
    check("4.3 tree: the sub-agent tree is kept across the restart", p2 and k2 and k2.parent == p2.id
          and k2.depth == 2 and p2.status == "idle")
    ok = wait(lambda: p2.status == "done", 20)
    check("4.3 tree: the child's result reached the parent, which then finished", ok and k2.status == "done"
          and "agent kid finished" in (p2.result or ""), p2.result)
    check("4.3 tree: and the parent reported to the orchestrator", any("lead" in b[0] for b in eng2.background))
    eng2.stop()


def main():
    want = [x for x in sys.argv[1:] if not x.startswith("-")] or list(GROUPS)
    for name in want:
        try:
            GROUPS[name]()
        except Exception as e:
            traceback.print_exc()
            check(f"{name} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    main()
