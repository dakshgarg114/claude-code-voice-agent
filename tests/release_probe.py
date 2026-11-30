"""Round 3, P5: runs INSIDE the release app's bundled Python (started by tests/release_check.py).

  <App>/Contents/Resources/python/bin/python3.12 -B release_probe.py <Resources> wizard|live <out.json>

Imports only the bundle's code (Resources/app), never the repo's. Silent: muted TTS (KOKORO_MUTE=1,
VOICE_AGENT_TEST_MUTE=1), the engine's set_listening is replaced so the mic can never open, and the data
dir is a throwaway one (VOICE_AGENT_DATA_DIR, set by the caller).

wizard: the real page in a HIDDEN webview on a fresh data dir: the setup wizard opens, the model step
        sees the cached models (HF_HOME from the caller), the Claude Code row answers.
download: P3, HF_HOME is a temp dir (from the caller): the wizard's ModelManager with the real
        subprocess downloader first fails against an unreachable endpoint (error + Retry), then downloads
        Kokoro with progress; detection sees it afterwards.
live:   a headless engine (setup completed in the throwaway settings) runs one spoken (muted) turn
        with claude-haiku-5-5; the kokoro-tts MCP server must run from the bundle; plus the app's own
        voice (AppVoice) from the bundle.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

RES = Path(sys.argv[1]).resolve()
MODE = sys.argv[2]
OUT = Path(sys.argv[3])
sys.path[:0] = [str(RES / "app"), str(RES)]
os.environ["KOKORO_MUTE"] = "1"
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")

checks: dict = {}
info: dict = {}


def done(code=None):
    bad = [k for k, v in checks.items() if not v]
    OUT.write_text(json.dumps({"checks": checks, "info": info, "failed": bad}, indent=1, default=str))
    os._exit(1 if bad else 0) if code is None else os._exit(code)


def module_files_outside_bundle(repo_hint: str) -> list[str]:
    """Modules loaded from the repo's own code (not from this bundle, which may sit in dist/)."""
    out = []
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", None) or ""
        if f and repo_hint and f.startswith(repo_hint) and not f.startswith(str(RES)):
            out.append(f)
    return out


def wait(cond, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def wizard_probe():
    import paths
    import main as appmain  # Resources/app/main.py
    import webview
    from engine import Engine

    info.update(name=paths.APP_NAME, version=paths.APP_VERSION, root=str(paths.ROOT),
                data=str(paths.DATA_DIR), python=sys.executable, home=str(Path.home()))
    checks["release identity from inside the bundle"] = (paths.IN_BUNDLE and paths.RELEASE
                                                       and paths.APP_NAME == "CVA")
    checks["running the bundled Python"] = sys.executable.startswith(str(RES / "python"))
    checks["data dir is the throwaway one"] = str(paths.DATA_DIR) == os.environ.get("VOICE_AGENT_DATA_DIR")
    checks["fresh data dir (no settings file)"] = not (paths.DATA_DIR / "settings.json").exists()

    api = appmain.Api()
    listen_calls = []
    eng = Engine(lambda ev: None)
    eng.set_listening = lambda on: listen_calls.append(on) or False      # never the real mic
    api._engine = eng
    win = webview.create_window("release-probe", url=str(paths.UI_DIR / "index.html"), js_api=api,
                                hidden=True, width=1100, height=760)
    api._window = win
    loaded = threading.Event()
    win.events.loaded += lambda: loaded.set()

    def run():
        try:
            eng.start()
            checks["page loaded"] = loaded.wait(30)
            js = win.evaluate_js
            checks["setup wizard opens on a fresh data dir"] = wait(
                lambda: js("!!(window.Wizard && window.Wizard.isOpen())"), 20)
            info["wizard_step"] = js("window.Wizard && window.Wizard.step()")
            info["wizard_title"] = js("(document.querySelector('#wizard h2') || {}).textContent || ''")
            st = api.wizard_state(True)
            info["models"] = [(m["repo"], m["status"]) for m in st["models"]]
            info["claude"] = st["claude"]
            want_cached = os.environ.get("PROBE_EXPECT_MODELS") == "cached"
            checks["model step detects the cached models"] = (
                all(m["status"] == "done" for m in st["models"]) if want_cached else True)
            checks["Claude Code sign-in status answers (bundled CLI)"] = st["claude"].get("logged_in") in (True, False)
            checks["wizard default workspace is ~/Desktop/Orchestrator"] = (
                st["default_workspace"] == str(Path.home() / "Desktop" / "Orchestrator"))
            checks["mic never opened"] = True not in listen_calls
            info["leaked_modules"] = module_files_outside_bundle(os.environ.get("PROBE_REPO", ""))
            checks["no module loaded from the repo"] = not info["leaked_modules"]
        except Exception as e:
            checks[f"exception: {e!r}"] = False
        try:
            eng.shutdown()
        except Exception:
            pass
        done()

    webview.start(run)
    done(1)


def live_probe():
    import paths
    from engine import Engine
    from voice import AppVoice

    info.update(name=paths.APP_NAME, python=sys.executable)
    events, turn_done = [], threading.Event()

    def emit(ev):
        events.append(ev)
        if ev.get("type") == "turn_done":
            turn_done.set()

    eng = Engine(emit)
    listen_calls = []
    eng.set_listening = lambda on: listen_calls.append(on) or False
    eng.start()
    if not wait(lambda: eng.turns is not None, 120):
        checks["engine started"] = False
        done()
    checks["engine started"] = True
    seen_server = []

    watch_done = threading.Event()

    def watch():          # is a kokoro-tts server from the bundle running (during the turn or the app's voice)?
        srv = str(RES / "tts" / "server.py")
        while not watch_done.is_set():
            ps = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True).stdout
            seen_server.extend(ln for ln in ps.splitlines() if srv in ln)
            time.sleep(0.3)

    threading.Thread(target=watch, daemon=True).start()
    eng.send_text("This is an automated test. Say exactly 'release check passed' out loud with your speak "
                  "tool, and don't use any other tools.")
    checks["text turn finished"] = turn_done.wait(240)
    msgs = eng.chat.get("messages", [])
    said = " ".join(m.get("text", "") for m in msgs if m.get("role") == "assistant").lower()
    info["assistant"] = said[:400]
    checks["haiku answered"] = "release check passed" in said or "release" in said
    errors = [e for e in events if e.get("type") == "error"]
    info["errors"] = [str(e)[:300] for e in errors]
    checks["no error events"] = not errors

    # the app's own voice (replay): AppVoice starts tts/server.py from the bundle, muted
    import asyncio

    async def own_voice():
        v = AppVoice(str(paths.DATA_DIR / "probe-state.json"), str(paths.DATA_DIR / "probe-stop"), mute=True)
        try:
            return await asyncio.wait_for(v.speak("Release check.", wait=True), 120)
        finally:
            await v.close()

    try:
        r = asyncio.run(own_voice())
        info["app_voice"] = r[:200]
        checks["app voice (kokoro-tts MCP) answers from the bundle"] = bool(r) and "error" not in r.lower()
    except Exception as e:
        info["app_voice"] = repr(e)
        checks["app voice (kokoro-tts MCP) answers from the bundle"] = False
    # 5.1: a muted session's speak tool answers without starting the server, so the bundled server is
    # seen during the app's own voice above (AppVoice), which is the one shared server in the app
    time.sleep(0.5)
    watch_done.set()
    info["kokoro_cmd"] = sorted(set(seen_server))[:3]
    checks["kokoro-tts server ran from the bundle with the bundled Python"] = any(
        ln.startswith(str(RES / "python")) for ln in seen_server)
    checks["mic never opened"] = True not in listen_calls
    info["leaked_modules"] = module_files_outside_bundle(os.environ.get("PROBE_REPO", ""))
    checks["no module loaded from the repo"] = not info["leaked_modules"]
    try:
        eng.shutdown()
    except Exception:
        pass
    done()


def download_probe():
    import paths
    import setup_wizard as sw

    hf_home = os.environ.get("HF_HOME", "")
    info.update(hf_home=hf_home, python=sys.executable)
    checks["HF_HOME is a temp dir"] = bool(hf_home) and "/.cache/huggingface" not in hf_home
    checks["downloader uses the bundled Python"] = paths.python_exe().startswith(str(RES / "python"))
    os.environ.pop("HF_HUB_OFFLINE", None)
    progress = []
    mm = sw.ModelManager(on_done=lambda mid: progress.append(("done", mid)))
    st = {m["id"]: m for m in mm.status()}
    checks["fresh cache: models missing"] = st["tts"]["status"] == "missing" and st["stt"]["status"] == "missing"

    os.environ["HF_ENDPOINT"] = "http://127.0.0.1:9"          # nothing listens there: must fail
    mm.start("tts")
    wait(lambda: mm.status()[1]["status"] != "downloading", 120)
    s1 = mm.status()[1]
    info["first_attempt"] = {k: s1[k] for k in ("status", "error")}
    checks["unreachable server -> error state (Retry offered)"] = s1["status"] == "error" and bool(s1["error"])

    os.environ.pop("HF_ENDPOINT")
    t0 = time.time()
    mm.start("tts")                                            # Retry
    seen = []
    while time.time() - t0 < 900:
        s2 = mm.status()[1]
        seen.append((s2["status"], s2["done"], s2["total"]))
        if s2["status"] != "downloading":
            break
        time.sleep(0.5)
    s2 = mm.status()[1]
    info["retry"] = {"status": s2["status"], "error": s2["error"], "secs": round(time.time() - t0, 1),
                     "progress_samples": len(seen), "max_done": max((x[1] for x in seen), default=0),
                     "total": s2["total"]}
    checks["retry downloads Kokoro"] = s2["status"] == "done"
    checks["progress reported while downloading"] = len({x[1] for x in seen if x[0] == "downloading"}) >= 2
    checks["on_done callback fired"] = ("done", "tts") in progress
    checks["detection sees the downloaded model"] = sw.is_cached(sw.MODELS[1]["repo"])
    checks["Parakeet still missing (only Kokoro downloaded)"] = not sw.is_cached(sw.MODELS[0]["repo"])
    blobs = Path(hf_home) / "hub" / "models--mlx-community--Kokoro-82M-bf16"
    checks["files landed under the temp HF_HOME"] = blobs.is_dir()
    done()


if __name__ == "__main__":
    {"wizard": wizard_probe, "live": live_probe, "download": download_probe}[MODE]()
