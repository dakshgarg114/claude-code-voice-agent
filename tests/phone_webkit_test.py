"""The real phone page (11.1a: the Mac window's UI, app/ui/index.html + phone_bridge.js) in WebKit (Safari's engine; Chrome on iOS uses it too) with
iPhone emulation, against tests/phone_stub_server.py (fake Claude, inaudible synthetic speech) through a
local TCP proxy that can throttle, reset or black-hole the link. Headless, and ALWAYS SILENT: the page
runs with ?mute=1 and an init script routes every AudioContext through a zero gain.

Needs Playwright with WebKit, which CVA doesn't ship; use a scratch venv:
  python3 -m venv /tmp/pw && /tmp/pw/bin/pip install playwright httpx numpy && /tmp/pw/bin/playwright install webkit
  /tmp/pw/bin/python tests/phone_webkit_test.py [--kbps 800 --delay-ms 80] [--shots build/phone-test]
      [--json build/phone-soak/webkit.json]

Steps: load (time to a rendered chat), mobile checks (no horizontal scroll, 44 px targets, 16 px input,
code blocks scroll in their box, light/dark, landscape), first message (reply + speech clips fetched), a
permission popup answered on the phone, a link reset, a 40 s black hole while the Mac finishes a reply
(shown afterwards without a reload?), the Mac app restarting. Screenshots go to --shots.
Feature parity (settings, sidebar, chats, images, voice chat, ...) is tests/phone_e2e_test.py.
"""

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from phone_soak import Proxy  # noqa: E402

TOKEN = "soak-token"
RESULTS, NUMBERS = [], {}
# Headless WebKit plays audio through the Mac's speakers: silence every way the page can make sound.
MUTE = """
(() => {
  const silent = (C) => C && class extends C {
    constructor(...a) { super(...a); const g = super.createGain(); g.gain.value = 0; g.connect(super.destination);
      Object.defineProperty(this, "destination", { get: () => g }); }
  };
  if (window.AudioContext) window.AudioContext = silent(window.AudioContext);
  if (window.webkitAudioContext) window.webkitAudioContext = silent(window.webkitAudioContext);
  HTMLMediaElement.prototype.play = function () { this.muted = true; return Promise.resolve(); };
  Object.defineProperty(HTMLMediaElement.prototype, "muted", { get: () => true, set: () => {} });
  window.speechSynthesis && (window.speechSynthesis.speak = () => {});
})();
"""
AUDIT = """
(() => {
  const W = innerWidth, H = innerHeight, bad = [];
  const app = document.getElementById("app"), dlg = document.getElementById("settings");
  for (const el of document.querySelectorAll("button, textarea, a, select, input")) {
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    if (st.display === "none" || st.visibility === "hidden" || r.width === 0 || r.height === 0) continue;
    if (el.closest(".sidebar") && !app.classList.contains("chats-open")) continue;     // a closed sheet
    if (el.closest(".rightbar") && !app.classList.contains("right-open")) continue;
    if (el.closest("dialog") && !el.closest("dialog").open) continue;
    if (el.closest(".rpanel:not(.on)") || el.closest(".off-tab")) continue;
    if (el.tagName === "INPUT" && (el.type === "checkbox" || el.type === "file" || el.type === "hidden")) continue;
    if (el.closest("pre, .written, .bubble")) continue;                                   // links in text
    if (el.tagName !== "A" && (r.width < 43.5 || r.height < 43.5)) bad.push(`${el.id || el.className || el.tagName} ${Math.round(r.width)}x${Math.round(r.height)}`);
    if (r.right > W + 1 || r.left < -1) bad.push(`${el.id || el.className || el.tagName} outside the screen`);
  }
  const pre = [...document.querySelectorAll("#messages .written pre")].map((p) => ({ fits: p.getBoundingClientRect().right <= W + 1,
    scrolls: ["auto", "scroll"].includes(getComputedStyle(p).overflowX) && p.scrollWidth > p.clientWidth }));
  const sc = document.getElementById("scroll");
  const comp = document.querySelector(".composer-wrap").getBoundingClientRect();
  return { hscroll: document.scrollingElement.scrollWidth > W + 1 || sc.scrollWidth > sc.clientWidth + 1,
    small: bad, inputFont: parseFloat(getComputedStyle(document.getElementById("input")).fontSize), pre,
    composerVisible: comp.bottom <= H + 1 && comp.top >= 0,
    bg: getComputedStyle(document.body).backgroundColor };
})()
"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def num(k, v, unit=""):
    NUMBERS[k] = v
    print(f"  {k:<40} {v}{(' ' + unit) if unit else ''}", flush=True)


def start_server(py, root, port):
    log = open(f"/tmp/cva-phone-webkit-{port}.log", "a")
    # default (inaudible) speech level: this test drives a browser
    p = subprocess.Popen([py, str(root / "tests" / "phone_stub_server.py"), "--port", str(port), "--chat-kb", "300",
                          "--token", TOKEN], stdout=subprocess.PIPE, stderr=log, text=True, cwd=str(root))
    t = time.time()
    while time.time() - t < 60:
        line = p.stdout.readline()
        if line.startswith("READY"):
            return p
        if not line and p.poll() is not None:
            break
    raise RuntimeError("stub server did not start")


async def wait_text(page, text, timeout):
    t0 = time.monotonic()
    try:
        await page.wait_for_function("(t) => document.getElementById('messages').innerText.includes(t)", arg=text,
                                     timeout=timeout * 1000, polling=100)
        return round(time.monotonic() - t0, 2)
    except Exception:
        return None


async def send(page, text):
    await page.fill("#input", text)
    await page.press("#input", "Enter")


async def link(page):
    return await page.evaluate("JSON.stringify(window.__phoneLink())")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-python", default=str(HERE.parent / ".venv" / "bin" / "python"))
    ap.add_argument("--root", default=str(HERE.parent))
    ap.add_argument("--port", type=int, default=8785)
    ap.add_argument("--kbps", type=int, default=0)
    ap.add_argument("--delay-ms", type=int, default=40)
    ap.add_argument("--shots", default=None, help="folder for screenshots")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    root = Path(args.root)
    shots = Path(args.shots) if args.shots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    srv = start_server(args.repo_python, root, args.port)
    px = await Proxy("127.0.0.1", args.port, kbps=args.kbps, delay_ms=args.delay_ms).start()
    url = f"http://127.0.0.1:{px.port}/?token={TOKEN}&mute=1"
    errors = []

    async def shot(page, name):
        if shots:
            await page.screenshot(path=str(shots / f"{name}.png"))

    try:
        async with async_playwright() as pw:
            browser = await pw.webkit.launch()
            ctx = await browser.new_context(**pw.devices["iPhone 15"])
            await ctx.add_init_script(MUTE)              # never any sound from the test page
            page = await ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))

            t0 = time.monotonic()
            await page.goto(url, wait_until="domcontentloaded", timeout=120000)
            await page.wait_for_function("document.querySelectorAll('#messages > *').length > 5", timeout=120000, polling=100)
            num("webkit.load_to_rendered_chat_s", round(time.monotonic() - t0, 2), "s")
            await page.wait_for_function("window.__phoneLink && __phoneLink().up", timeout=20000)
            check("the page says Connected", True)
            muted = await page.evaluate("(() => { const c = new AudioContext(); const d = c.destination; c.close(); "
                                        "return d instanceof GainNode && d.gain.value === 0; })()")
            check("test page is muted (AudioContext output through a zero gain)", muted)
            a = await page.evaluate(AUDIT)
            check("portrait: no horizontal scrolling", not a["hscroll"], a)
            check("portrait: every control is at least 44x44 and on screen", not a["small"], a["small"])
            check("input font is 16 px (no zoom on focus)", a["inputFont"] >= 16, a["inputFont"])
            check("the composer is on screen", a["composerVisible"])
            await shot(page, "01-portrait-light")

            t1 = time.monotonic()
            await send(page, "hello first message")
            got = await wait_text(page, "Done: hello first message", 60)
            num("webkit.first_reply_s", round(time.monotonic() - t1, 2) if got is not None else None, "s")
            check("first message: the reply shows", got is not None)
            ok = await page.wait_for_function("__phoneLink().clips >= 2", timeout=60000) is not None
            num("webkit.first_message_clips", await page.evaluate("__phoneLink().clips"))
            check("first message: speech clips fetched and decoded (muted)", ok)
            await asyncio.sleep(1.2)                                                 # (auto-scroll settles)
            await page.evaluate("document.getElementById('scroll').scrollTo(0, 0)")      # read back up, while ...
            async with httpx.AsyncClient(timeout=10) as c:                           # ... the Mac sends something
                await c.post(f"http://127.0.0.1:{args.port}/rpc", json={"method": "send_text", "args": ["code"]},
                             headers={"Cookie": f"va_phone={TOKEN}"})
            await wait_text(page, "Done: code", 30)
            await asyncio.sleep(0.3)
            st = await page.evaluate("({pill: !!document.querySelector('.follow-pill.on'), top: document.getElementById('scroll').scrollTop})")
            check("scrolled up: the view doesn't jump, a 'New messages' pill shows", st["pill"] and st["top"] < 50, st)
            await shot(page, "02-new-messages-pill")
            await page.click(".follow-pill.on")
            await asyncio.sleep(0.8)
            a = await page.evaluate(AUDIT)
            check("code blocks scroll inside their box (the page doesn't)",
                  a["pre"] and all(p["fits"] and p["scrolls"] for p in a["pre"]) and not a["hscroll"], a["pre"])
            await shot(page, "03-code-block")

            await send(page, "ask")
            await page.wait_for_selector("#prompts .prompt-card .btn.primary", timeout=30000)
            await page.evaluate("document.getElementById('scroll').scrollTo(0, 1e9)")
            await shot(page, "04-permission-prompt")
            await page.click("#prompts .prompt-card .btn.primary")
            check("a permission popup is answered on the phone",
                  await wait_text(page, "Done: ask -> PermissionResultAllow", 30) is not None)

            await page.click("#toggle-sidebar")
            await asyncio.sleep(0.4)
            a = await page.evaluate(AUDIT)
            check("chats sheet: 44 px targets, nothing off screen", not a["small"] and not a["hscroll"], a["small"])
            await shot(page, "05-chats-sheet")
            await page.click(".sheet-close[data-close=chats]")
            await asyncio.sleep(0.4)

            # 1) the link resets (RST)
            px.kill()
            t2 = time.monotonic()
            await asyncio.sleep(1)
            await send(page, "quiet after reset")
            got = await wait_text(page, "Done: quiet after reset", 60)
            num("webkit.after_reset_reply_s", round(time.monotonic() - t2, 2) if got is not None else None, "s")
            check("after a link reset, the next message's reply shows", got is not None, await link(page))
            await asyncio.sleep(1)
            st = await page.evaluate("(() => { const l = document.getElementById('scroll'); return {gap: l.scrollHeight - l.scrollTop - l.clientHeight, pill: !!document.querySelector('.follow-pill.on')}; })()")
            check("a burst of replies keeps the view at the end (no pill when following)", st["gap"] < 80 and not st["pill"], st)

            # 2) the network vanishes (no FIN) for 40 s while the Mac finishes a reply
            px.black = True
            async with httpx.AsyncClient(timeout=10) as c:
                await c.post(f"http://127.0.0.1:{args.port}/rpc", json={"method": "send_text", "args": ["quiet from the mac"]},
                             headers={"Cookie": f"va_phone={TOKEN}"})
            await asyncio.sleep(5)
            st = await page.evaluate("__phoneLink().up && !(document.getElementById('phone-link') && !document.getElementById('phone-link').hidden)")
            check("a short outage doesn't flicker the state yet (no pill after 5 s of quiet)", st, st)
            await asyncio.sleep(35)
            st = await page.evaluate("(() => { const p = document.getElementById('phone-link'); return p && !p.hidden ? p.textContent : null; })()")
            await shot(page, "06-reconnecting")
            check("a long outage shows ('Reconnecting…' / 'Offline' pill)", bool(st), st)
            px.black = False
            px.kill()
            got = await wait_text(page, "Done: quiet from the mac", 90)
            num("webkit.blackhole_recovery_s", got, "s after the network is back")
            check("after 40 s without network, the reply the Mac finished meanwhile shows (no reload)", got is not None,
                  await link(page))
            await send(page, "quiet after the black hole")
            ok = await wait_text(page, "Done: quiet after the black hole", 60)
            check("... and a new message goes through", ok is not None)

            # 3) the Mac app restarts (new server run, fresh chat): a new snapshot replaces the page's state
            srv.terminate()
            srv.wait(10)
            srv = start_server(args.repo_python, root, args.port)
            t4 = time.monotonic()
            try:
                await page.wait_for_function(
                    "!document.getElementById('messages').innerText.includes('quiet after the black hole')",
                    timeout=60000, polling=200)
                num("webkit.restart_resync_s", round(time.monotonic() - t4, 2), "s")
                check("after the Mac app restarts, the page shows its current state", True)
            except Exception:
                num("webkit.restart_resync_s", None)
                check("after the Mac app restarts, the page shows its current state", False, await link(page))
            await send(page, "quiet after restart")
            ok = await wait_text(page, "Done: quiet after restart", 60)
            check("... and messages work again", ok is not None)
            try:
                await page.wait_for_function("window.__phoneLink && __phoneLink().up", timeout=20000)
                check("connected again", True)
            except Exception:
                check("connected again", False, await link(page))

            # landscape and dark
            await page.set_viewport_size({"width": 852, "height": 393})
            await asyncio.sleep(0.5)
            a = await page.evaluate(AUDIT)
            check("landscape: no horizontal scrolling, composer on screen, 44 px targets",
                  not a["hscroll"] and a["composerVisible"] and not a["small"], a)
            await shot(page, "07-landscape")
            await page.set_viewport_size({"width": 393, "height": 852})
            light = a["bg"]
            await page.emulate_media(color_scheme="dark")
            await asyncio.sleep(0.3)
            dark = (await page.evaluate(AUDIT))["bg"]
            check("dark mode follows the system", dark != light, (light, dark))
            await shot(page, "08-portrait-dark")
            await browser.close()
    finally:
        srv.terminate()
        px.kill()
    num("webkit.js_errors", len(errors))
    check("no JS errors", not errors, errors[:3])
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({"numbers": NUMBERS, "results": RESULTS}, indent=1))
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    asyncio.run(main())
