"""Round 9 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round9_test.py              # every group
  .venv/bin/python tests/round9_test.py mcp safeio   # just some groups

The update flow itself (retries, closed stdout) is in tests/update_test.py.
Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r9-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(DATA / "claude-projects")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:200] if detail else ''}", flush=True)


# ------------------------------------------------------------------ 9.1 updater / logging

def group_mcp():
    import engine

    calls = []

    class Client:
        async def toggle_mcp_server(self, name, on):
            calls.append(name)
            raise RuntimeError(f"Server not found: {name}")

    fake = SimpleNamespace(settings={"disabled_mcp": ["claude.ai Notion", "claude.ai Slack", "claude.ai Gmail",
                                                      "mine", "other"]})

    async def refresh(client):
        pass
    fake.refresh_mcp = refresh
    buf = io.StringIO()
    old, sys.stdout = sys.stdout, buf
    try:
        asyncio.run(engine.Engine._apply_mcp(fake, Client()))
    finally:
        sys.stdout = old
    lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("mcp:")]
    check("9.1 claude.ai connectors are skipped when turning disabled servers off", calls == ["mine", "other"], calls)
    check("9.1 failures are one log line", len(lines) == 1 and "2 server(s)" in lines[0], lines)


def group_safeio():
    import safeio

    class Broken:
        def write(self, s):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")
    s = safeio.SafeStream(Broken())
    try:
        print("hello", file=s, flush=True)
        safeio.log("x", stream=Broken())
        ok = True
    except Exception as e:
        ok = e
    check("9.1 SafeStream and log() swallow BrokenPipeError", ok is True, ok)
    log = DATA / "logs" / "CVA.log"
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import safeio; time.sleep(0.3); "
            "m = safeio.install(sys.argv[2]); print('after', m, flush=True); "
            "print('err', file=sys.stderr, flush=True)")
    p = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "app"), str(log)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.close()
    p.stderr.close()
    rc = p.wait(30)
    text = log.read_text() if log.exists() else ""
    check("9.1 a closed stdout/stderr pipe is redirected to the log at launch", rc == 0 and "after [1, 2]" in text
          and "err" in text, (rc, text))
    p = subprocess.run([sys.executable, "-c", code, str(ROOT / "app"), str(DATA / "logs" / "file.log")],
                       stdout=open(DATA / "out.txt", "w"), stderr=subprocess.STDOUT)
    check("9.1 a regular-file stdout (the launcher's log) is left alone", "after []" in (DATA / "out.txt").read_text())
    import updater
    check("9.1 Updater.verify_app stays static (release_check.py calls it without an Updater)",
          isinstance(updater.Updater.__dict__["verify_app"], staticmethod))
    main_src = (ROOT / "app" / "main.py").read_text()
    check("9.1 main() installs safe stdio before the first print", main_src.index("safeio.install(")
          < main_src.index('starting: code'))


# ------------------------------------------------------------------ 9.2 lighter app

def _wav16(name="turn_um.wav"):
    import numpy as np
    import soundfile as sf
    a, sr = sf.read(str(ROOT / "tests" / "audio" / name), dtype="float32")
    assert sr == 16000
    return a if a.ndim == 1 else a.mean(1).astype(np.float32)


def group_slim():
    import numpy as np
    import vad_np

    a = _wav16()
    m = vad_np.load_silero_vad()
    p = np.array([m(a[j:j + 512]) for j in range(0, len(a) - 511, 512)])
    m.reset_states()
    p2 = np.array([m(a[j:j + 512]) for j in range(0, len(a) - 511, 512)])
    sil = vad_np.SileroVAD()
    q = np.array([sil(np.zeros(512, np.float32)) for _ in range(30)])
    check("9.2 numpy VAD: finds speech in a recording, none in silence, reset_states repeats it",
          0.1 < (p > 0.5).mean() < 0.9 and (q < 0.1).all() and np.allclose(p, p2), (float((p > 0.5).mean()), float(q.max())))
    try:
        import torch
        from silero_vad import load_silero_vad
        import warnings
        warnings.filterwarnings("ignore")
        tm = load_silero_vad()
        pt = np.array([tm(torch.from_numpy(a[j:j + 512].copy()), 16000).item() for j in range(0, len(a) - 511, 512)])
        check("9.2 numpy VAD = the torch Silero model (max difference < 1e-5)", np.abs(pt - p).max() < 1e-5,
              float(np.abs(pt - p).max()))
    except ImportError:
        print("SKIP  torch comparison (torch not installed)")
    sys.path.insert(0, str(ROOT / "app" / "shims"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("shim_filters", ROOT / "app" / "shims" / "librosa" / "filters.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    fb = shim.mel(sr=16000, n_fft=512, n_mels=128, fmin=0, fmax=8000, norm="slaney")
    check("9.2 librosa shim: mel filter bank shape and rows", fb.shape == (128, 257) and (fb.sum(1) > 0).all(), fb.shape)
    sys.path.remove(str(ROOT / "app" / "shims"))
    try:
        import librosa
        if not str(getattr(librosa, "__version__", "")).endswith("cva-shim"):
            ref = librosa.filters.mel(sr=16000, n_fft=512, n_mels=128, fmin=0, fmax=8000, norm="slaney")
            check("9.2 librosa shim = librosa.filters.mel", np.abs(ref - fb).max() < 1e-7, float(np.abs(ref - fb).max()))
    except ImportError:
        print("SKIP  librosa comparison (librosa not installed)")
    import denoise
    h = denoise._lowpass()
    rng = np.random.default_rng(3)
    xs = [rng.normal(size=n) for n in (100, 513, 7, 2000)]
    hist = np.zeros(len(h) - 1)
    ys = []
    for x in xs:
        y, hist = denoise.fir_filter(h, x, hist)
        ys.append(y)
    whole = np.convolve(np.concatenate(xs), h)[:sum(map(len, xs))]
    check("9.2 streaming FIR filter (denoise, no scipy) = one-shot convolution", np.abs(np.concatenate(ys) - whole).max() < 1e-12)
    req = (ROOT / "requirements.txt").read_text().lower()
    pins = {ln.split("==")[0].replace("_", "-") for ln in req.splitlines() if "==" in ln and not ln.startswith("#")}
    dropped = {"torch", "transformers", "scipy", "librosa", "numba", "llvmlite", "scikit-learn", "sympy", "silero-vad"}
    check("9.2 requirements.txt has none of the dropped packages", not (pins & dropped), pins & dropped)
    check("9.2 silero_vad (weights only) is installed with --no-deps", "silero_vad==" in (ROOT / "requirements-nodeps.txt").read_text())
    br, su = (ROOT / "build_release.sh").read_text(), (ROOT / "setup.sh").read_text()
    check("9.2 build_release.sh and setup.sh install requirements.txt with --no-deps",
          '--no-deps -r "$HERE/requirements.txt"' in br and "--no-deps -r requirements.txt" in su)
    va_src = (ROOT / "voice_agent.py").read_text()
    check("9.2 voice_agent no longer imports torch or silero_vad", "import torch" not in va_src
          and "from silero_vad" not in va_src)
    # espeak's short data path
    sys.path.insert(0, str(ROOT / "tts"))
    import espeak_path
    try:
        import espeakng_loader  # noqa: F401
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
        cache = DATA / "cache"
        old = espeak_path.MAX_LEN
        espeak_path.MAX_LEN = 10          # pretend the bundled path is too long
        try:
            got = espeak_path.ensure_short(cache)
            mtime = (Path(got) / ".cva-source").stat().st_mtime
            got2 = espeak_path.ensure_short(cache)
        finally:
            espeak_path.MAX_LEN = old
        check("9.2 espeak data copied to a short cache path once and used by phonemizer",
              got == str((cache / "espeak-ng-data").resolve()) and (Path(got) / "phontab").exists() and got2 == got
              and (Path(got) / ".cva-source").stat().st_mtime == mtime and EspeakWrapper._ESPEAK_DATA_PATH == got, got)
    except ImportError:
        print("SKIP  espeak path (espeakng_loader not installed)")


# ------------------------------------------------------------------ 9.3 Settings > About

def group_about():
    import app_info
    want = ("I'm Daksh Garg, an engineer at Silence Laboratories who ships threshold cryptography (MPC wallets) "
            "into real products like CoinDCX, MetaMask and ZenGo. Lately I build with AI agents: MCP servers, "
            "multi-agent systems on Claude, and tools like CVA. Codeforces Master, IIT (BHU) Varanasi.")
    a = app_info.about_info()
    check("9.3 About me is exactly the agreed text", a["about_me"] == want)
    check("9.3 links, license, version and build", a["website"] == "https://dakshgarg.dev"
          and a["repo"].startswith("https://github.com/") and a["license"] == "MIT" and a["version"] and a["build"], a)
    check("9.3 Why CVA and 4-6 history lines", "local-first" in a["why"] and "MIT" in a["why"]
          and 4 <= len(a["history"]) <= 6 and "Claude Code itself" in a["history"][-1])
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("9.3 About tab in Settings, links open in the browser, phone may read it",
          'data-stab="about"' in ui and "api.open_url(url)" in ui
          and '"about_info"' in (ROOT / "app" / "web_server.py").read_text())


# ------------------------------------------------------------------ 9.4 first-run setup

def group_setup():
    import setup_wizard as W

    class Eng:
        def __init__(self):
            self.settings = {"cwd": str(DATA / "ws"), "mode": "voice"}
            self.models_ready, self.listening, self.utterance_hook, self.modes, self.mics = True, False, None, [], []

        def update_settings(self, ch):
            self.settings.update(ch)
            return self.settings

        def set_mode(self, m):
            self.modes.append(m)
            self.settings["mode"] = m
            return self.settings

        def set_listening(self, on):
            self.mics.append(on)
    e, opened, spoken = Eng(), [], []
    wz = W.SetupWizard(e, downloader=lambda r, p: None, is_cached=lambda r: "parakeet" in r, opener=opened.append,
                       speak=spoken.append, claude_status=lambda: {"logged_in": True},
                       perm_status=lambda: {"mic": "authorized", "accessibility": False, "screen": None})
    st = wz.state(True)
    ids = [m["id"] for m in st["models"]]
    check("9.4 state: permissions (mic, accessibility, screen) and mode", st["permissions"] ==
          {"mic": "authorized", "accessibility": False, "screen": None} and st["mic"] == "authorized" and st["mode"] == "voice")
    vad = st["models"][-1]
    check("9.4 models: Parakeet, Kokoro, then the bundled voice detection (done, with its size)",
          ids == ["stt", "tts", "vad"] and vad["bundled"] and vad["status"] == "done" and vad["total"] > 100_000, st["models"])
    wz.open_pane("accessibility")
    wz.open_pane("screen")
    wz.open_pane("bogus")
    check("9.4 Grant opens the right System Settings pane", [o[1] for o in opened] ==
          [W.PANES["accessibility"], W.PANES["screen"], W.PANES["mic"]], opened)
    r = wz.play_voice()
    check("9.4 Play test voice needs the voice model first (plain words)", not r["ok"] and "voice model" in r["error"]
          and not spoken, r)
    wz.models.is_cached = lambda r: True
    wz.models.refresh()
    r = wz.play_voice()
    check("9.4 Play test voice speaks the test sentence", r["ok"] and spoken == [W.TEST_VOICE], (r, spoken))
    out = wz.finish({"mode": "typing", "auto_listen": True, "mute": False})
    check("9.4 finish: typing mode is applied and the mic stays closed", out["setup_completed"] and e.modes == ["typing"]
          and e.mics == [], (e.modes, e.mics))
    e2 = Eng()
    wz2 = W.SetupWizard(e2, claude_status=lambda: {"logged_in": None}, perm_status=lambda: {"mic": "unknown"})
    wz2.finish({"auto_listen": True})
    check("9.4 finish without a mode keeps voice and opens the mic when wanted", e2.modes == [] and e2.mics == [True])
    msgs = [W.friendly_error(OSError("Max retries exceeded with url (Caused by NameResolutionError)")),
            W.friendly_error(OSError(28, "No space left on device")), W.friendly_error(RuntimeError("weird"))]
    check("9.4 download errors in plain words", "internet connection" in msgs[0] and "disk space" in msgs[1]
          and msgs[2].startswith("The download didn't finish. Press Retry."), msgs)
    js = (ROOT / "app" / "ui" / "wizard.js").read_text()
    check("9.4 wizard has the six agreed steps and Skip setup",
          '["Welcome", "Claude sign-in", "Permissions", "Models", "Test", "Finish"]' in js and "skip-all" in js)
    readme = (ROOT / "README.md").read_text()
    check("9.4 README: Install in 1 minute with the Open Anyway steps", "### Install in 1 minute" in readme
          and "Open Anyway" in readme.split("### Install in 1 minute")[1].split("### a)")[0])


# ------------------------------------------------------------------ 9.5 images in chat

PNG_1x1 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


def loop_engine(settings=None):
    """A real Engine with its loop in a thread, but no models, mic or Claude session (as in round8_test)."""
    import threading
    import time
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
    return eng, events


def group_images():
    import json
    import engine as E

    eng, events = loop_engine()
    cid = eng.chat["id"]
    big = "A" * (E.MAX_IMAGE_BYTES * 2)
    stored = E.Engine.store_images(cid, [
        {"data": "data:image/png;base64," + PNG_1x1, "w": 1, "h": 1},
        {"data": PNG_1x1, "media_type": "image/jpeg"},            # labelled jpeg, really png: stored as png
        {"data": "R0lGODlhAQABAAAAACw=", "media_type": "image/gif"},   # a GIF header
        {"data": PNG_1x1, "media_type": "text/html"},            # refused: not an image type
        {"data": "not base64!!", "media_type": "image/png"},     # refused: bad data
        {"data": big, "media_type": "image/png"},                # refused: over 5 MB
    ])
    check("9.5 store_images: good ones saved (type from the bytes, not the label), bad ones skipped",
          [x["media_type"] for x in stored] == ["image/png", "image/png", "image/gif"] and stored[0]["w"] == 1
          and all((E.IMAGES_DIR / x["file"]).is_file() for x in stored) and stored[1]["file"].endswith(".png"), stored)
    check("9.5 image_path refuses paths outside the images folder", E.Engine.image_path("../" + cid + ".json") is None
          and E.Engine.image_path("../../settings.json") is None and E.Engine.image_path(stored[0]["file"]) is not None)
    url = eng.image_data_url(stored[0]["file"])
    check("9.5 image_data_url gives a data: URL for the page", url and url.startswith("data:image/png;base64,"), (url or "")[:40])
    got = []

    class C:
        async def query(self, prompt):
            if isinstance(prompt, str):
                got.append(prompt)
            else:
                async for m in prompt:
                    got.append(m)

    async def ens():
        return C()
    eng._ensure_client = ens
    asyncio.run_coroutine_threadsafe(eng._in(eng.active, eng._run_turn("what is this?", "text", [], images=stored[:1])),
                                     eng.loop).result(10)
    msg = got[0] if got else {}
    content = msg.get("message", {}).get("content", []) if isinstance(msg, dict) else []
    check("9.5 sent as one user message: image block(s) first, then the text",
          [b["type"] for b in content] == ["image", "text"] and content[0]["source"]["media_type"] == "image/png"
          and content[0]["source"]["data"] == PNG_1x1 and content[1]["text"] == "what is this?", str(msg)[:300])
    um = [m for m in eng.chat["messages"] if m.get("role") == "user"][-1]
    saved = json.loads((E.CHATS_DIR / f"{cid}.json").read_text())
    check("9.5 the message keeps the images and is saved with the chat (shown again after a restart)",
          um.get("images") == stored[:1] and any(m.get("images") == stored[:1] for m in saved["messages"]))
    got.clear()
    eng.busy = False
    asyncio.run_coroutine_threadsafe(eng._in(eng.active, eng._run_turn("", "text", [], images=stored[1:])), eng.loop).result(10)
    content = got[0]["message"]["content"] if got and isinstance(got[0], dict) else []
    check("9.5 images without text are sent alone", [b["type"] for b in content] == ["image", "image"], str(got)[:200])
    got.clear()
    eng.busy = False
    asyncio.run_coroutine_threadsafe(eng._in(eng.active, eng._run_turn("plain text", "text", [])), eng.loop).result(10)
    check("9.5 messages without images are still plain strings", got == ["plain text"], got)
    eng.chat["messages"].append({"role": "user", "text": "x"})
    eng.delete_chat(cid)
    check("9.5 deleting the chat deletes its images", not (E.IMAGES_DIR / cid).exists())
    import inspect
    src = inspect.getsource(E.Engine._turn_worker)
    check("9.5 queued turns carry images (4th item) and skip slash commands", "i[3] if len(i) > 3" in src
          and "not images" in src)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("9.5 composer: paste, drop, attach button, 2000 px downscale, thumbnails, lightbox",
          all(w in ui for w in ('addEventListener("paste"', '"drop"', 'id="attach-btn"', "IMG_MAX_SIDE = 2000",
                                'id="attach-strip"', 'id="img-view"', "api.chat_image")))
    check("9.5 the phone can send images and load them", '"chat_image"' in (ROOT / "app" / "web_server.py").read_text())


GROUPS = {"mcp": group_mcp, "safeio": group_safeio, "slim": group_slim, "about": group_about, "setup": group_setup,
          "images": group_images}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            GROUPS[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
