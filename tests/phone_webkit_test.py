"""The real phone page in WebKit (Safari's engine; Chrome on iOS uses it too) with iPhone emulation,
against tests/phone_stub_server.py (fake Claude, synthetic speech) through a local TCP proxy that can
throttle, reset or black-hole the link. No Claude calls; headless, so no sound or windows.

Needs Playwright with WebKit, which CVA doesn't ship; use a scratch venv:
  python3 -m venv /tmp/pw && /tmp/pw/bin/pip install playwright httpx && /tmp/pw/bin/playwright install webkit
  /tmp/pw/bin/python tests/phone_webkit_test.py [--repo-python .venv/bin/python] [--root <checkout>]
      [--kbps 800 --delay-ms 80] [--json build/phone-soak/webkit-after.json]

Steps: load (time to a rendered chat), first message (time until the reply and the speech arrive),
a link reset (all connections RST), a 40 s black hole (the phone's network vanishes without a FIN)
while the Mac finishes a reply (does it show up afterwards without a reload?), then the Mac app
restarting (the page must reload its state). Counts page JS errors.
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
RESULTS, NUMBERS = [], {}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def num(k, v, unit=""):
    NUMBERS[k] = v
    print(f"  {k:<40} {v}{(' ' + unit) if unit else ''}", flush=True)


def start_server(py, root, port):
    log = open(f"/tmp/cva-phone-webkit-{port}.log", "a")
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


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-python", default=str(HERE.parent / ".venv" / "bin" / "python"))
    ap.add_argument("--root", default=str(HERE.parent))
    ap.add_argument("--port", type=int, default=8785)
    ap.add_argument("--kbps", type=int, default=0)
    ap.add_argument("--delay-ms", type=int, default=40)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    root = Path(args.root)
    srv = start_server(args.repo_python, root, args.port)
    px = await Proxy("127.0.0.1", args.port, kbps=args.kbps, delay_ms=args.delay_ms).start()
    url = f"http://127.0.0.1:{px.port}/?token={TOKEN}"
    errors = []
    try:
        async with async_playwright() as pw:
            browser = await pw.webkit.launch()
            ctx = await browser.new_context(**pw.devices["iPhone 15"])
            page = await ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.add_init_script(MUTE)    # never any sound from the test page
            await page.add_init_script("""
              window.__pcm = 0; window.__ends = 0;
              const ES = window.EventSource;
              window.EventSource = function (u, o) { const es = new ES(u, o);
                if (String(u).includes('/audio/out')) { es.addEventListener('pcm', () => window.__pcm++);
                  es.addEventListener('ulaw', () => window.__pcm++); es.addEventListener('end', () => window.__ends++); }
                return es; };
              window.EventSource.prototype = ES.prototype; window.EventSource.CLOSED = 2;""")

            t0 = time.monotonic()
            await page.goto(url, wait_until="domcontentloaded", timeout=120000)
            await page.wait_for_function("document.querySelectorAll('#messages .msg-assistant').length > 5",
                                         timeout=120000, polling=100)
            num("webkit.load_to_rendered_chat_s", round(time.monotonic() - t0, 2), "s")

            t1 = time.monotonic()
            await send(page, "hello first message")
            got = await wait_text(page, "Step 5:", 60)
            num("webkit.first_reply_s", round(time.monotonic() - t1, 2) if got is not None else None, "s")
            check("first message: the reply shows", got is not None)
            ok = await page.wait_for_function("window.__ends > 0", timeout=60000) is not None
            num("webkit.first_speech_end_s", round(time.monotonic() - t1, 2), "s")
            check("first message: the speech arrives", ok and await page.evaluate("window.__pcm") > 0)

            # 1) the link resets (RST): EventSource should come back by itself or via the watchdog
            px.kill()
            t2 = time.monotonic()
            await asyncio.sleep(1)
            await send(page, "quiet after reset")
            got = await wait_text(page, "Done: quiet after reset", 60)
            num("webkit.after_reset_reply_s", round(time.monotonic() - t2, 2) if got is not None else None, "s")
            check("after a link reset, the next message's reply shows", got is not None,
                  await page.evaluate("window.__phoneLink ? JSON.stringify(window.__phoneLink()) : 'no __phoneLink'"))

            # 2) the phone's network vanishes (no FIN) for 40 s while the Mac finishes a reply
            px.black = True
            async with httpx.AsyncClient(timeout=10) as c:
                await c.post(f"http://127.0.0.1:{args.port}/rpc", json={"method": "send_text", "args": ["quiet from the mac"]},
                             headers={"Cookie": f"va_phone={TOKEN}"})
            await asyncio.sleep(40)
            px.black = False
            px.kill()                      # the old sockets are dead for good, as after a real network change
            t3 = time.monotonic()
            got = await wait_text(page, "Done: quiet from the mac", 90)
            num("webkit.blackhole_recovery_s", got, "s after the network is back")
            check("after 40 s without network, the reply the Mac finished meanwhile shows (no reload)", got is not None,
                  await page.evaluate("window.__phoneLink ? JSON.stringify(window.__phoneLink()) : 'no __phoneLink'"))
            t3 = time.monotonic()
            await send(page, "quiet after the black hole")
            ok = await wait_text(page, "Done: quiet after the black hole", 60)
            num("webkit.after_blackhole_reply_s", ok, "s")
            check("... and a new message goes through", ok is not None)

            # 3) the Mac app restarts (new server run, new chat): the page must reload its state
            srv.terminate()
            srv.wait(10)
            srv = start_server(args.repo_python, root, args.port)
            t4 = time.monotonic()
            try:   # the restarted stub has a fresh chat without "quiet after the black hole"
                await page.wait_for_function(
                    "!document.getElementById('messages').innerText.includes('quiet after the black hole')",
                    timeout=60000, polling=200)
                num("webkit.restart_resync_s", round(time.monotonic() - t4, 2), "s")
                check("after the Mac app restarts, the page shows its current state", True)
            except Exception:
                num("webkit.restart_resync_s", None)
                check("after the Mac app restarts, the page shows its current state", False)
            await send(page, "quiet after restart")
            ok = await wait_text(page, "Done: quiet after restart", 60)
            num("webkit.after_restart_reply_s", ok, "s")
            check("... and messages work again", ok is not None)
            banner = await page.evaluate("(() => { const b = document.getElementById('phone-link'); return b ? !b.hidden : null; })()")
            check("no 'Reconnecting' banner left once the link is back", not banner, banner)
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
