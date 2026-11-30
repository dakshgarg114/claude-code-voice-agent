"""6.8 live (haiku): with Screen control on, Claude gets the screen tools, a screenshot image reaches it
(it can say what's in the picture), and its click lands where it says, as a readable tool card.
The screen is FAKE (tests/round6_test.FakeScreen with a synthetic picture): nothing captures, clicks
or types on the real Mac. Muted, typing mode, throwaway data dir and workspace.

    .venv/bin/python tests/screen_live_test.py
"""
import json
import os
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ["VOICE_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="cva-screen-live-")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))
RES = []


def check(name, ok, detail=""):
    RES.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:300]}", flush=True)


def wait_for(cond, timeout):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.3)
    return False


def picture(w, h):
    """A white screen with one big red square (a "button") in the left half, an RGB PNG."""
    rows = []
    for y in range(h):
        row = bytearray(b"\x00")
        for x in range(w):
            red = w * 0.15 <= x < w * 0.35 and h * 0.4 <= y < h * 0.6
            row += b"\xdd\x22\x22" if red else b"\xff\xff\xff"
        rows.append(bytes(row))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


def main():
    ws = Path(tempfile.mkdtemp(prefix="cva-screen-ws-"))
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    (data / "settings.json").write_text(json.dumps({
        "cwd": str(ws), "mute": True, "auto_listen": False, "model": "haiku", "mode": "typing",
        "setup_completed": True, "unload_models_min": 0, "screen_control": True, "full_access": False}))
    import voice_agent as va

    class NoSTT:
        loaded, last_used = True, time.monotonic()
        def transcribe(self, a, release=False): return ""
        def unload(self): pass
        def load(self): pass

    class NoListener:
        def __init__(self, *a, **k):
            self.vad, self.stream, self.hearing, self.last_frame, self.level = None, None, False, 0, 0
        def start(self): pass
        def stop(self): pass
        def unload_vad(self): return False
    va.Transcriber, va.Listener = NoSTT, NoListener
    import screen
    import engine as _engine_first  # noqa: F401  (paths are fixed before round6_test changes the env)
    data_env = os.environ["VOICE_AGENT_DATA_DIR"]
    from round6_test import FakeScreen
    os.environ["VOICE_AGENT_DATA_DIR"] = data_env
    fake = FakeScreen()
    fake.windows = lambda: [{"id": 10, "app": "Finder", "title": "", "layer": 0, "bounds": [0, 0, 1512, 982]}]
    fake.capture_rect = lambda rect: (fake.actions.append(("capture", tuple(rect))), picture(756, 491))[1]
    fake.element_at = lambda x, y: {"role": "AXButton", "title": "OK"}
    from engine import Engine
    eng = Engine(lambda ev: None)
    eng.screen = screen.ScreenControl(fake)
    eng.start()
    wait_for(lambda: eng.models_ready and eng.client is not None, 60)
    sess = eng.active
    eng.send_text("Take a screenshot of my screen. There is one coloured square on it: what colour is it? Then click "
                  "the centre of that square once. Reply with just the colour.")
    wait_for(lambda: not sess.busy and any(m.get("role") == "assistant" and m.get("kind") == "text"
                                           for m in sess.chat["messages"]), 180)
    msgs = sess.chat["messages"]
    tools = [m for m in msgs if m.get("kind") == "tool"]
    names = [m.get("tool") for m in tools]
    check("Claude took a screenshot with the app tool", "mcp__app__screenshot" in names, names)
    reply = " ".join(m["text"] for m in msgs if m.get("role") == "assistant" and m.get("kind") == "text").lower()
    check("…and saw the picture (says red)", "red" in reply, reply[-120:])
    clicks = [a for a in fake.actions if a[0] == "click"]
    # the square spans x 15-35% and y 40-60% of a 1512x982-point display: centre 378, 491
    ok = clicks and 1512 * 0.15 <= clicks[-1][1] <= 1512 * 0.35 and 982 * 0.4 <= clicks[-1][2] <= 982 * 0.6
    check("its click landed on the square (image pixels mapped to screen points)", ok, clicks)
    cards = [m.get("text") for m in tools if m.get("tool") == "mcp__app__click"]
    check("the click shows as a readable tool card", cards and cards[0].startswith("Click at"), cards)
    eng.shutdown()
    print(f"\n{sum(RES)}/{len(RES)} passed", flush=True)
    os._exit(0 if all(RES) else 1)


if __name__ == "__main__":
    main()
