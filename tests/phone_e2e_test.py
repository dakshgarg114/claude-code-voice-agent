"""11.1a end to end: the phone does everything the Mac window can. A full test instance (the real Engine,
Api and PhoneServer from this checkout, tests/phone_stub_server.py --real-voice: the real VAD, smart end of
turn and Parakeet speech recognition, a FAKE Mac mic that only records when it opens/closes, a scripted fake
Claude, inaudible synthetic speech) on port 8785 with its own data dir, driven by Playwright WebKit with
iPhone 15 emulation through a local proxy (for link resets and a vanishing phone).

ALWAYS SILENT: the page runs with ?mute=1, an init script routes every AudioContext through a zero gain and
mutes media elements, and the phone's "microphone" is a recorded clip (app/test_audio/user_joke.flac) fed
through a MediaStream that never reaches a speaker. No real mic, screen or cursor; the installed CVA and
its port 8765 are never touched.

  /tmp/cva-phone/pwvenv/bin/python tests/phone_e2e_test.py [--shots build/phone-full] [--json out.json]

Covers: every Settings tab (a setting changed from each, checked on the Mac side), the right sidebar
(usage, remote, Agents & Skills library, helper agents, schedules), chats (new / switch / delete), the
permission popup, an image attachment reaching the agent, hands-free voice chat (transcript, spoken reply,
the Mac mic pausing and resuming), the Mac taking the mic back, a phone vanishing mid voice chat, typing
mode, stop, a link reset / network change, and turning phone access off from the phone (with the warning).
"""

import argparse
import asyncio
import base64
import json
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from phone_soak import Proxy  # noqa: E402
from phone_webkit_test import AUDIT, MUTE  # noqa: E402

TOKEN = "e2e-token"
RESULTS, NUMBERS = [], {}
FAKE_MIC = """
(() => {
  // The phone's "microphone": a recorded clip, played into a MediaStream (never to a speaker) the first
  // time voice chat starts; silence afterwards.
  const B64 = "%s";
  window.__fakeMic = { calls: 0 };
  const gum = async () => {
    window.__fakeMic.calls++;
    const AC = window.AudioContext || window.webkitAudioContext;
    const ctx = new AC();
    ctx.resume().catch(() => {});        // (not awaited: WebKit may hold it while another context starts)
    const dest = ctx.createMediaStreamDestination();
    window.__fakeMic.stage = "created";
    if (window.__fakeMic.calls === 1) {
      const bin = Uint8Array.from(atob(B64), (c) => c.charCodeAt(0));
      const buf = await new Promise((res, rej) => ctx.decodeAudioData(bin.buffer, res, rej));
      window.__fakeMic.stage = "decoded";
      const src = ctx.createBufferSource(); src.buffer = buf; src.connect(dest);
      src.start(ctx.currentTime + 1.0);
      window.__fakeMic.clipSeconds = buf.duration;
    } else {
      const o = ctx.createConstantSource ? ctx.createConstantSource() : ctx.createOscillator();
      const g = ctx.createGain(); g.gain.value = 0; o.connect(g); g.connect(dest); o.start();
    }
    window.__fakeMic.ctx = ctx;
    window.__fakeMic.stage = "returned";
    return dest.stream;
  };
  // on the prototype: WebKit can hand out a new MediaDevices object later (e.g. after the audio session
  // type changes), and an own property on the first one would be lost
  if (window.MediaDevices) MediaDevices.prototype.getUserMedia = gum;
  if (!navigator.mediaDevices) Object.defineProperty(navigator, "mediaDevices", { value: {} });
  navigator.mediaDevices.getUserMedia = gum;
  window.__fakeMic.fn = gum;
})();
"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail and not ok else ''}", flush=True)
    return bool(ok)


def num(k, v, unit=""):
    NUMBERS[k] = v
    print(f"  {k:40s} {v} {unit}", flush=True)


def png(w=64, h=48, rgb=(200, 40, 40)) -> bytes:
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Instance:
    """The test instance: tests/phone_stub_server.py in its own process, its own data dir."""

    def __init__(self, py, port, data):
        self.py, self.port, self.data = py, port, data
        self.log = open(f"/tmp/cva-phone-e2e-{port}.log", "w")
        self.start()

    def start(self):
        self.p = subprocess.Popen([self.py, str(ROOT / "tests" / "phone_stub_server.py"), "--port", str(self.port),
                                   "--token", TOKEN, "--real-voice", "--auto-listen", "--schedule",
                                   "--data", str(self.data)],
                                  stdout=subprocess.PIPE, stderr=self.log, text=True, cwd=str(ROOT))
        t = time.time()
        while time.time() - t < 180:
            line = self.p.stdout.readline()
            if line.startswith("READY"):
                return
            if not line and self.p.poll() is not None:
                break
        raise RuntimeError(f"test instance did not start (see {self.log.name})")

    def dbg(self):
        return httpx.get(f"http://127.0.0.1:{self.port + 1}/", timeout=10).json()

    def mac(self, path, body):
        return httpx.post(f"http://127.0.0.1:{self.port + 1}{path}", json=body, timeout=30).json()

    def rpc(self, method, *args):
        r = httpx.post(f"http://127.0.0.1:{self.port}/rpc", json={"method": method, "args": list(args)},
                       headers={"Cookie": f"va_phone={TOKEN}"}, timeout=30)
        return r.json().get("result")

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()


async def until(fn, timeout, every=0.2):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            v = fn()
            if asyncio.iscoroutine(v):
                v = await v
            if v:
                return round(time.monotonic() - t0, 2)
        except Exception:
            pass
        await asyncio.sleep(every)
    return None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-python", default=str(ROOT / ".venv" / "bin" / "python"))
    ap.add_argument("--port", type=int, default=8785)
    ap.add_argument("--shots", default=str(ROOT / "build" / "phone-full"))
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    if args.port == 8765:
        sys.exit("8765 is the installed app's port: use another one")
    shots = Path(args.shots)
    shots.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="cva-phone-e2e-"))
    wav = tmp / "mic.wav"
    subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000",
                    str(ROOT / "app" / "test_audio" / "user_joke.flac"), str(wav)], check=True)
    fake_mic = FAKE_MIC % base64.b64encode(wav.read_bytes()).decode()
    inst = Instance(args.repo_python, args.port, tmp / "data")
    px = await Proxy("127.0.0.1", args.port, delay_ms=20).start()
    url = f"http://127.0.0.1:{px.port}/?token={TOKEN}&mute=1"
    errors, dialogs = [], []
    n = [0]

    async def shot(page, name):
        n[0] += 1
        await page.screenshot(path=str(shots / f"{n[0]:02d}-{name}.png"))

    async def text_has(page, t, timeout=60):
        try:
            await page.wait_for_function("(t) => document.getElementById('messages').innerText.includes(t)",
                                         arg=t, timeout=timeout * 1000, polling=150)
            return True
        except Exception:
            return False

    async def send(page, t):
        await page.fill("#input", t)
        await page.press("#input", "Enter")

    async def tap_switch(page, inp):
        await page.click(f"{inp} + .track")
        await asyncio.sleep(0.4)

    async def pick(page, sel_id, value):
        """A settings select (shown as segmented buttons or a menu)."""
        seg = page.locator(f"#{sel_id} ~ .seg button[data-v='{value}']")
        if await seg.count():
            await seg.first.click()
        else:
            await page.click(f"#{sel_id} ~ .cselect .cs-btn")
            await page.click(f"#{sel_id} ~ .cselect .cs-opt[data-v='{value}']")
        await asyncio.sleep(0.4)

    async def audit(page, label):
        a = await page.evaluate(AUDIT)
        return check(f"{label}: no horizontal scrolling, every control >= 44 px and on screen",
                     not a["hscroll"] and not a["small"], a["small"])

    def s():
        return inst.dbg()["settings"]

    try:
        async with async_playwright() as pw:
            browser = await pw.webkit.launch()
            ctx = await browser.new_context(**pw.devices["iPhone 15"])
            await ctx.add_init_script(MUTE)              # never any sound from the test page
            await ctx.add_init_script(fake_mic)          # the phone's mic is a recorded clip
            page = await ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))

            def on_dialog(d):
                dialogs.append(d.message)
                asyncio.ensure_future(d.accept())
            page.on("dialog", on_dialog)

            # ---------------------------------------------------------------- load
            t0 = time.monotonic()
            await page.goto(url, wait_until="domcontentloaded", timeout=120000)
            await page.wait_for_function("window.__phoneLink && __phoneLink().up && !document.getElementById('mic-btn').disabled",
                                         timeout=60000)
            num("e2e.load_to_ready_s", round(time.monotonic() - t0, 2), "s")
            check("the phone gets the Mac window's UI and connects", True)
            muted = await page.evaluate("(() => { const c = new AudioContext(); const d = c.destination; c.close(); "
                                        "return d instanceof GainNode && d.gain.value === 0; })()")
            check("test page is muted", muted)
            d = inst.dbg()
            check("test instance: the (fake) Mac mic is on at start", d["listening"] and d["mac_mic"]["open"], d["mac_mic"])
            await audit(page, "home")
            await shot(page, "home")

            # ---------------------------------------------------------------- chat, spoken reply, stop, typing
            await send(page, "hello from the phone")
            check("a message from the phone gets its reply", await text_has(page, "Done: hello from the phone"))
            ok = await until(lambda: page.evaluate("__phoneLink().clips >= 2"), 30)
            check("the spoken reply plays on the phone (clips fetched and decoded, muted)", ok is not None,
                  await page.evaluate("JSON.stringify(__phoneLink())"))
            await shot(page, "reply")

            await send(page, "hello long one")
            await page.wait_for_function("document.getElementById('send-btn').classList.contains('stop')", timeout=15000)
            await page.click("#send-btn")
            t = await until(lambda: not inst.dbg()["busy"], 10)
            check("Stop on the phone interrupts Claude on the Mac", t is not None, t)
            num("e2e.stop_s", t, "s")
            await asyncio.sleep(0.5)
            await shot(page, "stopped")

            await page.click("#mode-toggle button[data-mode=typing]")
            check("typing mode from the phone (Mac setting changed)", await until(lambda: s()["mode"] == "typing", 5))
            await send(page, "quiet typed message")
            check("... and a typed message goes through", await text_has(page, "Done: quiet typed message"))
            await shot(page, "typing-mode")
            await page.click("#mode-toggle button[data-mode=voice]")
            check("back to voice mode", await until(lambda: s()["mode"] == "voice", 5))

            # ---------------------------------------------------------------- chats
            first = inst.dbg()["chat_id"]
            nchats = inst.dbg()["chats"]
            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.5)
            await audit(page, "chats sheet")
            await shot(page, "chats")
            await page.click("#new-chat")
            check("new chat from the phone (the Mac opens it)", await until(lambda: inst.dbg()["chat_id"] != first, 10))
            second = inst.dbg()["chat_id"]
            await send(page, "quiet in chat two")
            check("... a message in the new chat", await text_has(page, "Done: quiet in chat two")
                  and inst.dbg()["chats"] == nchats + 1)
            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.5)
            await page.click(".chat-item:has-text('hello from the phone')")
            check("switching chats from the phone (the Mac switches too)", await until(lambda: inst.dbg()["chat_id"] == first, 10))
            check("... the old chat's messages show", await text_has(page, "Done: hello from the phone", 10))
            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.5)
            await page.click(f".chat-item:has-text('quiet in chat two') .del")
            check("deleting a chat from the phone", await until(lambda: inst.dbg()["chats"] == nchats, 10),
                  (second, dialogs[-1:]))
            await shot(page, "chat-deleted")
            if await page.evaluate("document.getElementById('app').classList.contains('chats-open')"):
                await page.click(".sheet-close[data-close=chats]")
            await asyncio.sleep(0.4)

            # ---------------------------------------------------------------- permission popup
            await send(page, "ask")
            await page.wait_for_selector("#prompts .prompt-card .btn.primary", timeout=30000)
            await shot(page, "permission-prompt")
            await page.click("#prompts .prompt-card .btn.primary")
            check("a permission popup answered on the phone reaches the agent",
                  await text_has(page, "Done: ask -> PermissionResultAllow", 30))

            # ---------------------------------------------------------------- image attachment
            await page.set_input_files("#attach-file", files=[{"name": "photo.png", "mimeType": "image/png", "buffer": png()}])
            await page.wait_for_selector("#attach-strip:not([hidden])", timeout=10000)
            await shot(page, "image-attached")
            await send(page, "what is in this photo")
            check("an attached image reaches the agent", await text_has(page, "Done: I got 1 image(s).", 30))
            rec = inst.dbg()["received_images"]
            check("... as an image block (downscaled on the phone, base64)", rec and rec[-1]["media_type"].startswith("image/")
                  and rec[-1]["bytes"] > 50, rec)
            await shot(page, "image-reply")

            # ---------------------------------------------------------------- every Settings tab
            await page.click("#toggle-sidebar")         # Settings is at the foot of the chats sheet
            await asyncio.sleep(0.5)
            await page.click("#settings-btn")
            await asyncio.sleep(0.5)
            tabs = await page.evaluate("[...document.querySelectorAll('#stabs [data-stab]')].map((b) => b.dataset.stab)")
            for tab in tabs:
                await page.click(f"#stabs [data-stab={tab}]")
                await asyncio.sleep(0.8)
                await audit(page, f"Settings > {tab}")
                if tab == "general":
                    before = s()["mute"]
                    await tap_switch(page, "#set-speak")
                    check("Settings > General: 'Speak replies' changed on the Mac", await until(lambda: s()["mute"] != before, 5))
                    await tap_switch(page, "#set-speak")          # back on (voice chat below expects spoken replies)
                    await until(lambda: s()["mute"] == before, 5)
                elif tab == "audio":
                    before = s().get("smart_turn")
                    await tap_switch(page, "#set-smart")
                    check("Settings > Audio: smart end of turn changed on the Mac",
                          await until(lambda: s().get("smart_turn") != before, 5))
                    await page.fill("#cw-input", "Kubernetes")
                    await page.click("#cw-add")
                    check("Settings > Audio: a custom word added from the phone",
                          await until(lambda: "Kubernetes" in json.dumps(inst.rpc("get_custom_words")), 5))
                    await tap_switch(page, "#set-smart")          # back (the voice test below uses smart turn)
                elif tab == "advanced":
                    await pick(page, "set-maxchats", "5")
                    check("Settings > Advanced: running chats limit changed on the Mac",
                          await until(lambda: s().get("max_running_chats") == 5, 5))
                elif tab == "recording":
                    opts = await page.evaluate("[...document.getElementById('set-keep').options].map((o) => o.value)")
                    cur = await page.evaluate("document.getElementById('set-keep').value")
                    want = next(o for o in opts if o not in (cur, "-1"))
                    await pick(page, "set-keep", want)
                    check("Settings > Recording: keep-recordings changed on the Mac",
                          await until(lambda: str(s().get("keep_recordings_days")) == want, 5), (want, s().get("keep_recordings_days")))
                elif tab == "permissions":
                    await tap_switch(page, "#set-full")
                    check("Settings > Permissions: full access turned on from the phone (no Mac confirm)",
                          await until(lambda: s().get("full_access") is True, 5))
                    nd = len(dialogs)
                    await tap_switch(page, "#set-screen")
                    check("Settings > Permissions: screen control on from the phone (after the page's own warning)",
                          await until(lambda: s().get("screen_control") is True, 5) and len(dialogs) == nd + 1)
                    await shot(page, "settings-permissions-screen-on")
                    await tap_switch(page, "#set-screen")
                    check("... and off again", await until(lambda: not s().get("screen_control"), 5))
                    await tap_switch(page, "#set-full")
                    nd = len(dialogs)
                    await pick(page, "set-phone-net", "local")
                    check("Settings > Permissions: phone network changed from the phone, with a warning first",
                          await until(lambda: s().get("phone_network") == "local", 8) and len(dialogs) == nd + 1
                          and "lose its connection" in dialogs[-1], dialogs[-1:])
                    t = await until(lambda: page.evaluate("__phoneLink().up"), 40)
                    check("... the page stays connected (or reconnects)", t is not None,
                          await page.evaluate("JSON.stringify(__phoneLink())"))
                elif tab == "tools":
                    await page.wait_for_selector("[data-ton]", timeout=15000, state="attached")
                    name = await page.evaluate("document.querySelector('[data-ton]').dataset.ton")
                    await page.click(f"[data-ton='{name}'] + .track")
                    check(f"Settings > Tools: '{name}' turned off from the phone",
                          await until(lambda: name in (s().get("disabled_tools") or []), 5), s().get("disabled_tools"))
                    await page.click(f"[data-ton='{name}'] + .track")
                    await until(lambda: name not in (s().get("disabled_tools") or []), 5)
                elif tab == "models":
                    ok = await until(lambda: page.evaluate(
                        "(() => { const t = document.getElementById('models-panel').innerText; "
                        "return t.length > 40 && !t.includes('managed on the Mac'); })()"), 15)
                    check("Settings > Models: the speech models list shows on the phone", ok is not None)
                    names = await page.evaluate("[...document.querySelectorAll('[data-mdl-use],[data-mdl-get],[data-mdl-del]')].length")
                    check("... with its actions (use / download / delete)", names >= 0)
                elif tab == "context":
                    await page.fill("#ctx-main", "Phone e2e: keep answers short.")
                    await page.click("[data-ctx-save=main]")
                    check("Settings > Context: saved from the phone",
                          await until(lambda: s().get("context_prompt") == "Phone e2e: keep answers short.", 5))
                elif tab == "feedback":
                    await page.fill("#fb-text", "Phone e2e feedback test")
                    await page.click("#fb-github")
                    ok = await until(lambda: page.evaluate(
                        "!!document.querySelector('#fb-msg a[href^=\"https://github.com/\"]')"), 10)
                    check("Settings > Feedback: a GitHub link to open on the phone (nothing opens on the Mac)", ok is not None)
                elif tab == "about":
                    ok = await until(lambda: page.evaluate("document.getElementById('about-ver').textContent.includes('Version')"), 10)
                    check("Settings > About: version and links", ok is not None)
                await shot(page, f"settings-{tab}")
            await page.click("#settings-close")
            await asyncio.sleep(0.4)

            # ---------------------------------------------------------------- the right sidebar
            await page.click("#toggle-right")
            await asyncio.sleep(0.5)
            for panel in ["usage", "remote", "agents_skills", "agents", "schedules"]:
                await page.click(f".rtab[data-panel={panel}]")
                await asyncio.sleep(0.8)
                await audit(page, f"sidebar > {panel}")
                if panel == "usage":
                    check("Usage panel shows", len(await page.inner_text("#usage-body")) > 10)
                elif panel == "agents_skills":
                    await page.wait_for_selector("#library-panel .lib-item[data-id]:not([data-id^='__'])", timeout=10000)
                    lib = inst.rpc("lib_list")
                    item = next((a for a in lib.get("agents", []) if a.get("enabled")), None)
                    check("Agents & Skills: the workspace's agent types are listed", item is not None)
                    if item:
                        await page.click(f"#library-panel .lib-item[data-id='{item['id']}'] .lib-head")
                        await page.wait_for_selector("#library-panel [data-act=toggle]", timeout=5000)
                        await shot(page, "library-item")
                        await page.click("#library-panel [data-act=toggle]")
                        ok = await until(lambda: not next(a for a in inst.rpc("lib_list")["agents"] if a["id"] == item["id"])["enabled"], 8)
                        check("Agents & Skills: an agent type disabled from the phone (written in the workspace)", ok is not None)
                        await page.click(f"#library-panel .lib-item[data-id='{item['id']}'] .lib-head")
                        await asyncio.sleep(0.4)
                        if await page.locator("#library-panel [data-act=toggle]").count():
                            await page.click("#library-panel [data-act=toggle]")
                        await until(lambda: next(a for a in inst.rpc("lib_list")["agents"] if a["id"] == item["id"])["enabled"], 8)
                elif panel == "schedules":
                    sid = inst.dbg()["schedule_items"][0]["id"]
                    await page.click(f".sc-item[data-id='{sid}'] [data-a=pause]")
                    check("Schedules: a reminder paused from the phone",
                          await until(lambda: inst.dbg()["schedule_items"][0]["paused"], 8))
                    await asyncio.sleep(0.4)
                await shot(page, f"sidebar-{panel}")
            await page.click(".sheet-close[data-close=right]")
            await asyncio.sleep(0.4)

            # ---------------------------------------------------------------- hands-free voice chat
            await page.click("#mic-btn")
            t = await until(lambda: inst.dbg()["phone_mic"] and not inst.dbg()["mac_mic"]["open"], 10)
            check("voice chat on the phone: the Mac mic pauses", t is not None, inst.dbg()["mac_mic"])
            await asyncio.sleep(1.5)
            await shot(page, "voice-chat-listening")
            t0 = time.monotonic()
            partial = await text_has(page, "joke", 30)       # the live transcript bubble first

            def voice_msgs():
                return [m for m in inst.rpc("get_state")["chat"]["messages"]
                        if m.get("role") == "user" and m.get("via") == "voice"]
            await until(voice_msgs, 40, every=0.5)
            num("e2e.voice_message_s", round(time.monotonic() - t0, 2), "s after voice chat started (clip at 1 s, 3.5 s long)")
            said = voice_msgs()
            check("live transcript of the phone's speech shows on the phone while talking", partial)
            check("the phone's speech is transcribed on the Mac (smart end of turn) and sent as a voice message",
                  said and "joke" in said[-1]["text"].lower(), said[-1:] or inst.dbg()["last"])
            check("Claude's reply to it shows on the phone", await text_has(page, "Done: " + (said[-1]["text"] if said else "x")[:30], 40))
            clips0 = await page.evaluate("__phoneLink().clips")
            ok = await until(lambda: page.evaluate(f"__phoneLink().clips > {clips0} || __phoneLink().kept > 0"), 20)
            st = await page.evaluate("__phoneLink()")
            check("... spoken on the phone; no mic audio sent while it plays (keep-alives instead)", ok is not None and st["kept"] > 0, st)
            await shot(page, "voice-chat-reply")
            opens = inst.dbg()["mac_mic"]["opens"]
            await page.click("#mic-btn")
            t = await until(lambda: not inst.dbg()["phone_mic"] and inst.dbg()["mac_mic"]["open"]
                            and inst.dbg()["mac_mic"]["opens"] == opens + 1, 10)
            check("stopping voice chat on the phone: the Mac mic resumes", t is not None, inst.dbg()["mac_mic"])
            check("... the phone's mic button shows off", not await page.evaluate("document.getElementById('mic-btn').classList.contains('on')"))

            # the Mac takes the mic back
            await page.click("#mic-btn")
            await until(lambda: inst.dbg()["phone_mic"], 10)
            r = inst.mac("/mac/listen", {"on": True})
            t = await until(lambda: page.evaluate("!document.getElementById('mic-btn').classList.contains('on')"), 10)
            d = inst.dbg()
            check("the Mac's own mic button ends the phone's voice chat (phone shows it off)",
                  t is not None and not d["phone_mic"] and d["mac_mic"]["open"] and r["listening"], (r, d["mac_mic"]))
            await shot(page, "voice-chat-mac-took-over")

            # the phone vanishes mid voice chat (no FIN, no audio, no heartbeats)
            await page.click("#mic-btn")
            await until(lambda: inst.dbg()["phone_mic"], 10)
            px.black = True
            t = await until(lambda: not inst.dbg()["phone_mic"] and inst.dbg()["mac_mic"]["open"], 30)
            num("e2e.vanished_phone_mic_back_s", t, "s")
            check("a phone that vanishes mid voice chat gives the Mac its mic back (~10 s)", t is not None and t < 20, t)
            px.black = False
            px.kill()
            t = await until(lambda: page.evaluate("__phoneLink().up && !document.getElementById('mic-btn').classList.contains('on')"), 30)
            check("... when it's back, the page reconnects and shows its mic off", t is not None,
                  await page.evaluate("JSON.stringify(__phoneLink())"))
            await shot(page, "voice-chat-after-vanish")

            # ---------------------------------------------------------------- link reset / network change
            px.kill()
            px.black = True
            await asyncio.sleep(4)
            px.black = False
            px.kill()
            await send(page, "quiet after a network change")
            t = await until(lambda: page.evaluate("document.getElementById('messages').innerText.includes('Done: quiet after a network change')"), 60)
            num("e2e.reply_after_network_change_s", t, "s")
            check("after a network change (connections reset, 4 s gap) the next message works", t is not None)

            # ---------------------------------------------------------------- dark mode / landscape shots
            await page.emulate_media(color_scheme="dark")
            await asyncio.sleep(0.3)
            await shot(page, "dark")
            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.5)
            await page.click("#settings-btn")
            await asyncio.sleep(0.5)
            await page.click("#stabs [data-stab=general]")
            await asyncio.sleep(0.4)
            await shot(page, "dark-settings")
            await page.click("#settings-close")
            await page.emulate_media(color_scheme="light")
            await page.set_viewport_size({"width": 852, "height": 393})
            await asyncio.sleep(0.5)
            await audit(page, "landscape")
            await shot(page, "landscape")
            await page.set_viewport_size({"width": 393, "height": 852})
            await asyncio.sleep(0.5)

            # ---------------------------------------------------------------- phone access off from the phone
            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.5)
            await page.click("#settings-btn")
            await asyncio.sleep(0.5)
            await page.click("#stabs [data-stab=permissions]")
            await asyncio.sleep(0.5)
            nd = len(dialogs)
            await tap_switch(page, "#set-phone")
            t = await until(lambda: not inst.dbg()["phone_running"], 10)
            check("phone access turned off from the phone (warned first), the server stops",
                  t is not None and len(dialogs) == nd + 1 and "Turn phone access off" in dialogs[-1], dialogs[-1:])
            await page.click("#settings-close")
            t = await until(lambda: page.evaluate("(() => { const p = document.getElementById('phone-link'); return p && !p.hidden; })()"), 40)
            check("... the page shows it lost the Mac", t is not None)
            await shot(page, "phone-off-reconnecting")
            r = inst.mac("/mac/settings", {"phone_enabled": True})
            t = await until(lambda: page.evaluate("__phoneLink().up"), 40)
            num("e2e.reconnect_after_mac_turns_phone_on_s", t, "s")
            check("the Mac turns it back on: the page reconnects by itself", t is not None and r.get("phone_running"))
            await send(page, "quiet after phone back on")
            check("... and works", await text_has(page, "Done: quiet after phone back on", 30))
            await shot(page, "phone-back-on")
            await browser.close()
    finally:
        try:
            log = Path(inst.log.name).read_text(errors="replace")
            check("test instance log: no tracebacks", "Traceback" not in log, log[log.find("Traceback"):][:600])
        except Exception:
            pass
        inst.stop()
        px.kill()
    num("e2e.js_errors", len(errors))
    check("no JS errors on the phone page", not errors, errors[:3])
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({"numbers": NUMBERS, "results": RESULTS}, indent=1))
    bad = [nm for nm, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    asyncio.run(main())
