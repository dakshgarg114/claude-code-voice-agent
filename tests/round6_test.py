"""Round 6 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round6_test.py              # every group
  .venv/bin/python tests/round6_test.py vocabulary   # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
(The 6.1/6.2 UI checks are in ui_smoke_test.py / phone_ui_test.py; 6.3 is tests/echo_test.py.)
"""

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r6-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(DATA / "claude-projects")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    d = str(detail)
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + d[:300]) if d else ''}", flush=True)


GROUPS = {}


def group(fn):
    GROUPS[fn.__name__] = fn
    return fn


# ---------------------------------------------------------------- 6.4 fuzzy vocabulary

@group
def vocabulary():
    import vocab
    v = vocab.CustomWords(DATA / "vocab-r6.json")         # 10.4: a fresh file with the default words
    fixed = {
        "clot code": "Claude Code",
        "open clot code please": "open Claude Code please",
        "Clot Code.": "Claude Code.",
        "clawed code": "Claude Code",
        "cloud code": "Claude Code",
        "clod code is great": "Claude Code is great",
        "C V A": "CVA",
        "start c v a now": "start CVA now",
    }
    for heard, want in fixed.items():
        check(f"6.4 '{heard}' -> '{want}'", v.apply(heard) == want, v.apply(heard))
    # with only "Claude Code" as a custom word, the fuzzy matcher catches the sound-alikes
    bare = vocab.CustomWords(DATA / "vocab-r6-bare.json", defaults=["Claude Code"])
    for heard in ("clot code", "clawed code", "cloud code", "clod code"):
        check(f"6.4 fuzzy alone: '{heard}' -> 'Claude Code'", bare.apply(heard) == "Claude Code", bare.apply(heard))
    safe = ["a cloud computing course", "cold code", "close code", "clock code", "glad code", "load code",
            "the clot is gone", "my clot coat", "I like code", "the cloud", "dale scale",
            "the cat clawed the sofa", "Claude stops when you talk"]
    for t in safe:
        check(f"6.4 left alone: {t!r}", v.apply(t) == t, v.apply(t))
    check("6.4 phonetic keys keep vowel positions", vocab.phonetic("clot") == vocab.phonetic("claude") == vocab.phonetic("clawed")
          == vocab.phonetic("cloud") and vocab.phonetic("cold") != vocab.phonetic("clot"),
          [vocab.phonetic(w) for w in ("clot", "claude", "clawed", "cloud", "cold")])
    v.fuzzy = False
    check("6.4 'Fix near-misses' off: 'clot code' stays", v.apply("clot code") == "clot code")
    # the app applies the vocabulary (fuzzy included) to final and live transcripts
    src = (ROOT / "app" / "engine.py").read_text()
    check("6.4 final transcripts go through the vocabulary (with fuzzy matching)",
          "self.vocab.apply(self.stt.transcribe(audio, release=True))" in src and "fuzzy=bool(self.settings.get(\"vocab_fuzzy\", True))" in src)


# ---------------------------------------------------------------- 6.5 Tailscale only + HTTPS

class FakeRun:
    """subprocess.run stand-in: maps an argument tuple (after the CLI path) to (code, stdout, stderr)."""
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, cmd, capture_output=True, text=True, timeout=None):
        import subprocess
        self.calls.append(list(cmd))
        r = self.table.get(tuple(cmd[1:]))
        if r == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout, output="Serve is not enabled on your tailnet.\nTo enable, visit:\n\n         https://login.tailscale.com/f/serve?node=nABC123\n")
        code, out, err = r if r else (1, "", "unknown command")
        return type("R", (), {"returncode": code, "stdout": out, "stderr": err})()


@group
def tailscale_https():
    import tailscale
    import web_server as ws
    cli = "/fake/tailscale"
    check("6.5 serve command: tailscale serve --bg <port> (to localhost)", tailscale.serve_command(8765, cli) == [cli, "serve", "--bg", "8765"])
    ok_out = ("Available within your tailnet:\n\nhttps://studio-mac.tail1a2b3.ts.net/\n|-- / proxy http://127.0.0.1:8765\n\n"
              "Serve started and running in the background.\nTo disable the proxy, run: tailscale serve --https=443 off\n")
    r = tailscale.setup_https(8765, runner=FakeRun({("serve", "--bg", "8765"): (0, ok_out, "")}), cli=cli)
    check("6.5 setup: parses the https://….ts.net address", r["ok"] and r["url"] == "https://studio-mac.tail1a2b3.ts.net/", r)
    fr = FakeRun({("serve", "--bg", "8765"): (0, "Serve started.\n", ""),
                  ("status", "--json"): (0, json.dumps({"Self": {"DNSName": "studio-mac.tail1a2b3.ts.net."}}), "")})
    r = tailscale.setup_https(8765, runner=fr, cli=cli)
    check("6.5 setup: falls back to the MagicDNS name from status --json", r["ok"] and r["url"] == "https://studio-mac.tail1a2b3.ts.net/"
          and fr.calls[1][1:] == ["status", "--json"], r)
    r = tailscale.setup_https(8765, runner=FakeRun({("serve", "--bg", "8765"): "timeout"}), cli=cli)
    check("6.5 setup: Serve not enabled -> the enable link, not a crash", not r["ok"] and r["enable_link"] == "https://login.tailscale.com/f/serve?node=nABC123"
          and "enable" in r["message"].lower(), r)
    r = tailscale.setup_https(8765, runner=FakeRun({("serve", "--bg", "8765"): (1, "", "Tailscale is stopped.")}), cli=cli)
    check("6.5 setup: Tailscale stopped -> says so", not r["ok"] and "isn't connected" in r["message"], r["message"])
    real_cli = tailscale.cli_path
    tailscale.cli_path = lambda: None
    try:
        r = tailscale.setup_https(8765, runner=FakeRun({}))
        check("6.5 setup: Tailscale not installed -> install hint", not r["ok"] and "isn't installed" in r["message"], r["message"])
    finally:
        tailscale.cli_path = real_cli
    check("6.5 Tailscale address from the CLI", tailscale.ip4(runner=FakeRun({("ip", "-4"): (0, "100.101.102.103\n", "")}), cli=cli) == "100.101.102.103")
    ifc = "lo0: flags\n\tinet 127.0.0.1 netmask 0xff000000\nen0: flags\n\tinet 192.168.1.20 netmask\nutun4: flags\n\tinet 100.88.1.2 --> 100.88.1.2 netmask 0xffffffff\n"
    check("6.5 ... or from the interfaces (100.64/10 only)", tailscale.interface_ip(ifc) == "100.88.1.2"
          and tailscale.interface_ip("inet 192.168.1.2\ninet 100.200.1.1") is None)
    check("6.5 bind: Tailscale only = localhost + the 100.x address", ws.bind_hosts("tailscale", "100.88.1.2") == ["127.0.0.1", "100.88.1.2"])
    check("6.5 bind: Tailscale down = localhost only", ws.bind_hosts("tailscale", None) == ["127.0.0.1"])
    check("6.5 bind: This Mac = localhost; LAN = every interface", ws.bind_hosts("local", "100.88.1.2") == ["127.0.0.1"]
          and ws.bind_hosts("lan", None) == ["0.0.0.0"])
    check("6.5 old settings keep their meaning", ws.network_mode({"phone_lan": True}) == "lan" and ws.network_mode({"phone_lan": False}) == "local"
          and ws.network_mode({"phone_network": "tailscale", "phone_lan": True}) == "tailscale")
    # a real PhoneServer in Tailscale mode, with a fake Tailscale lookup (nothing touches the real tailnet)
    from phone_test import FakeEngine, FakeApi, req
    eng = FakeEngine()
    eng.settings.update({"phone_network": "tailscale", "phone_https_url": None})
    srv = ws.PhoneServer(FakeApi(eng), eng)
    srv.tailscale_ip = lambda: None
    started = srv.start(port=0)
    info = srv.info()
    check("6.5 Tailscale only but Tailscale is off: localhost only, with a note", started and srv.hosts == ["127.0.0.1"] and info["network"] == "tailscale"
          and "isn't connected" in (info["note"] or "") and info["tailscale_url"] is None, info)
    r, _ = req(srv.port, "GET", "/")
    check("6.5 the token is still required", r.status == 403, r.status)
    calls = []
    srv.tailscale_ip = lambda: (calls.append(1), "100.88.1.2")[1]
    check("6.5 wanted addresses once Tailscale is up", srv._wanted_hosts() == ["127.0.0.1", "100.88.1.2"] and calls)
    srv.stop()
    eng.settings["phone_https_url"] = "https://studio-mac.tail1a2b3.ts.net/"
    srv.ts_ip = "100.88.1.2"
    info = srv.info()
    check("6.5 pairing link prefers the secure address, with the token", info["pair_url"] == f"https://studio-mac.tail1a2b3.ts.net/?token={eng.settings['phone_token']}", info["pair_url"])
    # QR of the pairing link decodes back to it (macOS CoreImage's own QR reader)
    import qr
    try:
        import Quartz
        from Foundation import NSData
        png = qr.to_png(qr.encode(info["pair_url"]), scale=6)
        img = Quartz.CIImage.imageWithData_(NSData.dataWithBytes_length_(png, len(png)))
        det = Quartz.CIDetector.detectorOfType_context_options_(Quartz.CIDetectorTypeQRCode, None, {Quartz.CIDetectorAccuracy: Quartz.CIDetectorAccuracyHigh})
        got = [f.messageString() for f in det.featuresInImage_(img)]
        check("6.5 pairing QR decodes to the link (CoreImage)", got == [info["pair_url"]], got)
        lens = [1, 30, 77, 120, 300]
        ok = all([f.messageString() for f in det.featuresInImage_(Quartz.CIImage.imageWithData_(NSData.dataWithBytes_length_(p, len(p))))] == [t]
                 for t in ("x" * n for n in lens) for p in [qr.to_png(qr.encode(t), scale=5)])
        check("6.5 QR generator: several sizes decode", ok)
    except ImportError as e:
        check("6.5 QR decode (CoreImage unavailable, skipped)", True, e)
    svg = qr.to_svg(qr.encode("hello"))
    check("6.5 QR as SVG", svg.startswith("<svg") and "<path" in svg)


@group
def settings_migration():
    import engine as E
    old = {"phone_enabled": True, "phone_lan": True, "smart_turn": False, "mute": False}
    ch = E.apply_migrations(old)
    check("6.5 migration: LAN -> Tailscale only (once)", ch.get("phone_network") == "tailscale" and ch.get("phone_lan") is False, ch)
    check("6.6 migration: smart end of turn on (once)", ch.get("smart_turn") is True, ch)
    again = E.apply_migrations({**old, **ch})
    check("6.5/6.6 migrations run only once", again == {}, again)
    user_off = {**old, **ch, "smart_turn": False}
    check("6.6 turning it off after the migration sticks", E.apply_migrations(user_off) == {})
    check("6.5/6.6 new install: defaults, nothing to migrate", E.apply_migrations(None) == {}
          and E.DEFAULT_SETTINGS["smart_turn"] is True and E.DEFAULT_SETTINGS["phone_network"] == "tailscale")
    # a real Engine on an old settings file: migrated and written, nothing else written
    d = Path(tempfile.mkdtemp(prefix="cva-r6-mig-"))
    (d / "settings.json").write_text(json.dumps({"cwd": str(d), "smart_turn": False, "phone_lan": True, "mute": True}))
    import subprocess
    code = ("import sys, json; sys.path[:0]=[sys.argv[1]+'/app', sys.argv[1]]\n"
            "import engine; e=engine.Engine(lambda ev: None)\n"
            "print(json.dumps({k: e.settings.get(k) for k in ('smart_turn','phone_network','phone_lan','migrations')}))\n"
            "print(open(sys.argv[2]).read().replace(chr(10), ' '))\n"
            "e.update_settings({'phone_lan': True}); print(e.settings['phone_network'])\n"
            "e.update_settings({'phone_network': 'local'}); print(e.settings['phone_lan'])\n"
            "e.update_settings({'phone_network': 'bogus'}); print(e.settings['phone_network'])\n")
    env = {**os.environ, "VOICE_AGENT_DATA_DIR": str(d), "VOICE_AGENT_CLAUDE_PROJECTS": str(d / "cp")}
    out = subprocess.run([sys.executable, "-c", code, str(ROOT), str(d / "settings.json")], capture_output=True, text=True,
                         env=env, timeout=120).stdout.strip().splitlines()
    first = json.loads(out[0]) if out else {}
    saved = json.loads(out[1]) if len(out) > 1 else {}
    out = out[:1] + out[2:]
    check("6.5/6.6 Engine migrates an old settings file", first.get("smart_turn") is True and first.get("phone_network") == "tailscale"
          and first.get("phone_lan") is False and set(first.get("migrations") or []) == set(E.MIGRATIONS), first)
    check("6.5 phone_lan and phone_network stay in step", out[1:4] == ["lan", "False", "local"], out[1:])
    check("6.5/6.6 the settings file isn't written at load (migrated in memory)", saved == {"cwd": str(d), "smart_turn": False, "phone_lan": True, "mute": True}, saved)
    after = json.loads((d / "settings.json").read_text())
    check("6.5/6.6 ...and saved, with the 'done' list, at the next change", after.get("smart_turn") is True
          and set(after.get("migrations") or []) == set(E.MIGRATIONS) and after.get("phone_network") == "local", {k: after.get(k) for k in ("smart_turn", "migrations", "phone_network")})


@group
def phone_voice_setting():
    import asyncio as aio
    import app_tools
    from round4_test import SettingsEngine, app_tools_for
    e = SettingsEngine()
    e.settings["phone_network"] = "tailscale"
    tools = app_tools_for(e)
    n = len(e.prompts)
    aio.run(tools["change_setting"]({"name": "phone_network", "value": "this mac"}))
    check("6.5 voice: 'who can connect' = this Mac, no popup", e.settings.get("phone_network") == "local" and len(e.prompts) == n, e.settings.get("phone_network"))
    aio.run(tools["change_setting"]({"name": "who can connect", "value": "lan"}))
    check("6.5 voice: LAN needs the popup", len(e.prompts) == n + 1 and e.prompts[-1]["tool"] == "phone_network", e.prompts[-1:])


# ---------------------------------------------------------------- 6.6 smart end of turn

@group
def smart_turn():
    """Synthetic sentences with a 1.8 s pause in the middle, through the real Listener (Silero VAD),
    Parakeet and the turn-end policy, as the app does it (1.0 s pause to send)."""
    import numpy as np
    import soundfile as sf
    import voice_agent as va
    from turn_end import TurnEndPolicy, seems_unfinished
    import engine as E
    from make_echo_fixtures import TURNS
    check("6.6 smart end of turn is on by default", E.DEFAULT_SETTINGS["smart_turn"] is True)
    stt = va.Transcriber()
    results = {}
    for smart in (True, False):
        for name, (_, _, want) in TURNS.items():
            audio, sr = sf.read(ROOT / "tests" / "audio" / f"{name}.wav", dtype="float32")
            turns, pauses = [], []

            def needed(a):
                text = stt.transcribe(a)
                secs = TurnEndPolicy(1.0, smart=True).needed_silence(text)
                pauses.append((text, secs))
                return secs
            lis = va.Listener(lambda a: turns.append(stt.transcribe(a)), 1.0, lambda: False, on_speech_start=lambda: None,
                              needed_silence=needed if smart else None)
            lis.stream = object()
            t0 = 1000.0
            for j in range(0, len(audio) - 512 + 1, 512):
                lis.process(audio[j:j + 512], t0 + (j + 512) / sr)
            results[(name, smart)] = (turns, pauses)
            if smart:
                ok = len(turns) == (1 if want == "wait" else 2)
                check(f"6.6 smart on: '{name}' -> {'one turn (waited)' if want == 'wait' else 'two turns'}", ok, (turns, pauses))
    cut = sum(1 for (n, sm), (t, _) in results.items() if not sm and TURNS[n][2] == "wait" and len(t) > 1)
    waits = sum(1 for n in TURNS if TURNS[n][2] == "wait")
    check(f"6.6 with it off, {cut}/{waits} of the unfinished sentences are cut in two (what you hit)", cut >= waits - 1, cut)
    for t in ("Open the file called", "Send a message saying", "Compare it with", "Show me everything except"):
        check(f"6.6 sounds unfinished: {t!r}", seems_unfinished(t + "."))
    for t in ("Can you check the weather for?", "Remind me too.", "Tell her that the file is called"):
        check(f"6.6 sounds unfinished (speech-recognition punctuation): {t!r}", seems_unfinished(t))
    for t in ("What time is it?", "Turn off the lights.", "Thanks.", "I think so.", "Call him.", "What is it for?",
              "Who did you go with?", "Where is it from?", "Can you help?", "Me too.", "I love you too."):
        check(f"6.6 sounds finished: {t!r}", not seems_unfinished(t))


# ---------------------------------------------------------------- 6.7 small fixes

@group
def small_fixes():
    progress = (ROOT / "docs" / "dev-history" / "PROGRESS.md").read_text()
    check("6.7 PROGRESS: no stale 'todo' rows for 5.9 / 5.12", "| 5.9 Tools tab (and the missing Grep) | todo |" not in progress
          and "| 5.12 Release script | todo |" not in progress)
    import engine as E
    eng = E.Engine(lambda ev: None)
    events = []
    eng.emit = events.append

    class FakeClient:
        def __init__(self):
            self.n = 0

        async def get_mcp_status(self):
            self.n += 1
            st = "pending" if self.n < 3 else "connected"
            return {"mcpServers": [
                {"name": "mail", "status": st, "scope": "user", "tools": [] if st == "pending" else [{"name": "search"}]},
                {"name": "github", "status": "failed", "scope": "user", "error": "spawn npx ENOENT", "tools": []}]}
    fc = FakeClient()
    eng.active.client = fc
    E.MCP_FIRST_DELAY, E.MCP_PENDING_RETRY = 0.01, (0.01, 0.01, 0.01, 0.01)
    import asyncio as aio
    aio.run(eng.refresh_mcp(fc))
    tv = eng.tools_overview()
    gm = next(x for x in tv["mcp"] if x["name"] == "mail")
    gh = next(x for x in tv["mcp"] if x["name"] == "github")
    check("6.7 a server that was still connecting is asked again until it settles", fc.n == 3 and gm["status"] == "connected"
          and gm["tools"] == ["search"], (fc.n, gm["status"]))
    check("6.7 failures keep their reason", gh["status"] == "failed" and gh["error"] == "spawn npx ENOENT")
    check("6.7 every status change reaches the Tools tab", sum(1 for e in events if e.get("type") == "tools") == 3)
    fc2 = FakeClient()
    fc2.n = 10                    # already connected: one question only
    eng.active.client = fc2
    aio.run(eng.refresh_mcp(fc2))
    check("6.7 no extra polling when nothing is pending", fc2.n == 11)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("6.7 the Tools tab asks for fresh status when opened, and shows 'connecting…'", "loadTools(true); }   // 6.7" in ui
          and 'm.status === "pending" ? "connecting…"' in ui)


# ---------------------------------------------------------------- 6.8 screen control (fakes only)

def _png(w, h):
    import struct
    import zlib
    raw = zlib.compress(b"".join(b"\x00" + bytes(w) for _ in range(h)), 1)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


class FakeScreen:
    """Two displays (a Retina main one, and an external one up and to the right), a few windows, and
    Accessibility elements by region. Records every action; never touches the real screen."""
    settle_s = 0.0

    def __init__(self):
        self.actions, self.perms = [], {"screen_recording": True, "accessibility": True}
        self.dialog_stays = False
        self.focused = {"role": "AXTextField"}

    def permissions(self):
        return dict(self.perms)

    def displays(self):
        return [{"id": 1, "bounds": [0, 0, 1512, 982], "scale": 2.0, "main": True},
                {"id": 2, "bounds": [1512, -200, 1920, 1080], "scale": 1.0, "main": False}]

    def windows(self):
        return [{"id": 77, "app": "SecurityAgent", "title": "", "layer": 0, "bounds": [600, 300, 300, 200]},
                {"id": 55, "app": "Code", "title": "Allow folder access?", "layer": 0, "bounds": [100, 100, 400, 200]},
                {"id": 10, "app": "Safari", "title": "Shop", "layer": 0, "bounds": [0, 0, 1512, 982]}]

    def window_at(self, x, y):
        for w in self.windows():
            bx, by, bw, bh = w["bounds"]
            if bx <= x < bx + bw and by <= y < by + bh:
                if w["id"] == 55 and not self.dialog_stays and any(a[0] == "click" for a in self.actions):
                    continue          # the dialog went away after the click
                return w
        return None

    def element_at(self, x, y):
        if 1000 <= x < 1200 and 800 <= y < 850:
            return {"role": "AXButton", "title": "Place your order", "app": "Safari"}
        if 1000 <= x < 1200 and 700 <= y < 740:
            return {"role": "AXTextField", "subrole": "AXSecureTextField", "app": "Safari"}
        return {"role": "AXButton", "title": "Allow"}

    def focused_element(self):
        return self.focused

    def capture_rect(self, rect):
        self.actions.append(("capture", tuple(rect)))
        d = next(d for d in self.displays() if d["bounds"] == list(rect))
        return _png(int(rect[2] * d["scale"]), int(rect[3] * d["scale"]))

    def capture_window(self, wid):
        self.actions.append(("capture_window", wid))
        w = next(w for w in self.windows() if w["id"] == wid)
        return _png(int(w["bounds"][2] * 2), int(w["bounds"][3] * 2))

    @staticmethod
    def downscale(png, max_edge):
        import screen
        return screen.downscale(png, max_edge)      # the real Quartz resize, on a synthetic image

    def click(self, x, y, button="left", double=False):
        self.actions.append(("click", round(x, 1), round(y, 1), button, double))

    def move(self, x, y):
        self.actions.append(("move", round(x, 1), round(y, 1)))

    def scroll(self, x, y, dy, dx=0):
        self.actions.append(("scroll", round(x, 1), round(y, 1), dy, dx))

    def type_text(self, text):
        self.actions.append(("type", text))

    def press(self, code, flags):
        self.actions.append(("press", code, flags))

    def activate(self, name):
        return name.lower() == "safari"


@group
def screen_control():
    import asyncio as aio
    import app_tools
    import labels
    import screen
    import web_server
    import engine as E
    from round4_test import SettingsEngine, app_tools_for
    check("6.8 off by default", E.DEFAULT_SETTINGS["screen_control"] is False)
    off = SettingsEngine()
    names_off = set(app_tools_for(off))
    on = SettingsEngine()
    on.settings["screen_control"] = True
    names_on = set(app_tools_for(on))
    tools8 = {"screenshot", "list_windows", "focus_app", "click", "move", "scroll", "type_text", "press_keys"}
    check("6.8 the screen tools exist only while it's on", not (tools8 & names_off) and tools8 <= names_on, sorted(tools8 - names_on))
    check("6.8 the phone may turn it on too (11.1a, the user's decision; it confirms first)",
          "update_settings" not in web_server.RPC_DENY and "screen_permissions" not in web_server.RPC_DENY)

    fake = FakeScreen()
    eng = SettingsEngine()
    eng.settings["screen_control"] = True
    eng.screen = screen.ScreenControl(fake)
    t = {x.name: x.handler for x in app_tools.screen_tools(eng)}
    run = aio.run

    r = run(t["screenshot"]({}))
    img = r["content"][0]
    check("6.8 screenshot: an image Claude can see, downscaled to 1568 px", img["type"] == "image" and img["mimeType"] == "image/jpeg"
          and eng.screen.last["w"] == 1568 and eng.screen.last["h"] == 1018 and "1568x1018" in r["content"][1]["text"],
          (eng.screen.last, r["content"][1]["text"][:80]))
    run(t["click"]({"x": 1400, "y": 900}))
    a = fake.actions[-1]
    check("6.8 Retina: image pixels -> screen points (1400,900 in a 1568-px image of a 1512-pt display)",
          a[0] == "click" and abs(a[1] - 1350.0) < 0.1 and abs(a[2] - 868.2) < 0.1, a)
    run(t["screenshot"]({"display": 1}))
    run(t["click"]({"x": 0, "y": 0}))
    run(t["click"]({"x": 1568, "y": 882, "double": True}))
    check("6.8 second display: top left and bottom right map to its global points", fake.actions[-2][1:3] == (1512.0, -200.0)
          and fake.actions[-1][1:3] == (3432.0, 880.0) and fake.actions[-1][4] is True, fake.actions[-2:])
    run(t["screenshot"]({"window_id": 55}))
    run(t["click"]({"x": 400, "y": 200}))
    check("6.8 window screenshot: coordinates relative to the window", fake.actions[-1][1:3] == (300.0, 200.0), fake.actions[-1])
    r = run(t["click"]({"x": 5000, "y": 5}))
    check("6.8 outside the screenshot -> an error, no click", r.get("is_error") and "outside" in r["content"][0]["text"])
    run(t["screenshot"]({}))
    n = len(fake.actions)
    eng.events.clear()
    r = run(t["click"]({"x": 750 * 1568 / 1512, "y": 400 * 1018 / 982}))     # on the SecurityAgent window
    check("6.8 macOS security prompt: not clicked, the user is alerted", r.get("is_error") and len(fake.actions) == n
          and any(e.get("type") == "toast" and "security prompt" in e.get("text", "") for e in eng.events), r["content"][0]["text"][:100])
    sx, sy = 1568 / 1512, 1018 / 982
    eng.confirm = False
    p0 = len(eng.prompts)
    r = run(t["click"]({"x": 1100 * sx, "y": 820 * sy}))
    check("6.8 payment button: asks first; 'no' = not clicked", len(eng.prompts) == p0 + 1 and "payment" in eng.prompts[-1]["label"]
          and fake.actions[-1][0] != "click" and "said no" in r["content"][0]["text"], eng.prompts[-1:])
    r = run(t["click"]({"x": 1100 * sx, "y": 720 * sy}))
    check("6.8 password field: asks first", "password" in eng.prompts[-1]["label"] and fake.actions[-1][0] != "click")
    eng.confirm = True
    run(t["click"]({"x": 1100 * sx, "y": 820 * sy}))
    check("6.8 ... and clicks when the user says yes", fake.actions[-1][0] == "click")
    fake.focused = {"role": "AXTextField", "subrole": "AXSecureTextField"}
    eng.confirm = False
    p0 = len(eng.prompts)
    r = run(t["type_text"]({"text": "hunter2"}))
    check("6.8 typing into a password field asks first ('no' = nothing typed)", len(eng.prompts) == p0 + 1
          and not any(a[0] == "type" for a in fake.actions), r["content"][0]["text"])
    fake.focused = {"role": "AXTextField"}
    run(t["type_text"]({"text": "4111 1111 1111 1111"}))
    check("6.8 a card number asks first", len(eng.prompts) == p0 + 2 and not any(a[0] == "type" for a in fake.actions))
    eng.confirm = True
    run(t["type_text"]({"text": "hello world"}))
    check("6.8 ordinary typing goes straight through", fake.actions[-1] == ("type", "hello world") and len(eng.prompts) == p0 + 2)
    run(t["press_keys"]({"keys": "cmd+shift+t"}))
    check("6.8 shortcuts: cmd+shift+t", fake.actions[-1] == ("press", 17, 0x100000 | 0x20000), fake.actions[-1])
    r = run(t["press_keys"]({"keys": "cmd+banana"}))
    check("6.8 unknown keys are refused", r.get("is_error"))
    run(t["scroll"]({"x": 784, "y": 509, "dy": -5}))
    run(t["move"]({"x": 0, "y": 0}))
    check("6.8 scroll and move", fake.actions[-2][0] == "scroll" and fake.actions[-2][3] == -5 and fake.actions[-1] == ("move", 0.0, 0.0))
    check("6.8 focus_app", "in front" in run(t["focus_app"]({"name": "Safari"}))["content"][0]["text"]
          and run(t["focus_app"]({"name": "Nope"})).get("is_error"))
    r = run(t["list_windows"]({}))
    check("6.8 list_windows", "55: Code — Allow folder access?" in r["content"][0]["text"])
    # a dialog that ignores the synthetic click
    fake.dialog_stays = True
    run(t["screenshot"]({}))
    eng.events.clear()
    r = run(t["click"]({"x": 300 * sx, "y": 200 * sy}))
    check("6.8 a dialog still there after the click: 'may have been ignored' + alert", "may have ignored" in r["content"][0]["text"]
          and any(e.get("type") == "toast" for e in eng.events), r["content"][0]["text"][-160:])
    fake.perms["screen_recording"] = False
    r = run(t["screenshot"]({}))
    check("6.8 Screen Recording off: says how to turn it on", r.get("is_error") and "Screen Recording" in r["content"][0]["text"])
    check("6.8 every action is logged in plain words", eng.screen.log[-1].startswith("Double-") or len(eng.screen.log) > 10, eng.screen.log[-4:])
    lab = [labels.describe(f"mcp__app__{n}", a)["label"] for n, a in (("click", {"x": 10, "y": 20, "double": True}), ("type_text", {"text": "abc"}),
                                                                      ("press_keys", {"keys": "cmd+s"}), ("screenshot", {"app": "Safari"}))]
    check("6.8 readable tool cards", lab == ["Click twice at 10, 20", "Type 3 characters", "Press keys cmd+s", "Look at the screen (Safari)"], lab)
    check("6.8 orchestrator instruction: 'check my screen' and stuck-on-a-dialog helpers", "check my screen" in (ROOT / "app" / "app_tools.py").read_text().lower()
          and "stuck" in (ROOT / "app" / "app_tools.py").read_text() and "screen_control" in (ROOT / "app" / "prompts.py").read_text())
    # voice: turning it on needs the popup
    v = SettingsEngine(confirm=False)
    tv = app_tools_for(v)
    run(tv["change_setting"]({"name": "screen_control", "value": "on"}))
    check("6.8 by voice: turning it on needs the popup (denied -> stays off)", not v.settings.get("screen_control")
          and v.prompts and v.prompts[-1]["tool"] == "screen_control")
    # the real Accessibility library loads (read-only: AXIsProcessTrusted never shows a prompt)
    try:
        trusted = screen._AX().trusted()
        check("6.8 Accessibility API reachable (read-only check, no prompt)", trusted in (True, False), trusted)
    except Exception as e:
        check("6.8 Accessibility API reachable", False, e)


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
