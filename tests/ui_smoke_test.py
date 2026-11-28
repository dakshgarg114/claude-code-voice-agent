"""UI smoke test in a HIDDEN pywebview window: temp data dir, muted TTS, mic off, no audio.
Boots the real page with the real Api/Engine, then feeds synthetic engine events and checks the DOM.

  .venv/bin/python tests/ui_smoke_test.py            # main page (setup already completed)
  .venv/bin/python tests/ui_smoke_test.py --wizard   # R6: drive the first-run setup wizard

The wizard run uses a temp workspace path, stubbed model downloads, a stubbed mic permission, and a
stubbed voice test (a fake transcript goes through engine.utterance_hook). The real mic is never
opened and nothing is played. It prints WIZARD PASS / WIZARD FAIL and exits non-zero on failure.
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIZARD = "--wizard" in sys.argv
data = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(data)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
if WIZARD:
    # no truthy setup_completed -> the wizard opens; cwd is a temp folder (never the live workspace)
    start_ws = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-ws0-"))
    (data / "settings.json").write_text(json.dumps({"cwd": str(start_ws), "mute": True, "auto_listen": False,
                                                    "model": "claude-haiku-5-5", "setup_completed": False}))
else:
    (data / "settings.json").write_text(json.dumps({"cwd": str(ROOT / "workspace-template"), "mute": True,
                                                    "auto_listen": False, "model": "claude-haiku-5-5",
                                                    "setup_completed": True}))
sys.argv = [sys.argv[0]]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))
import main as appmain  # noqa: E402
import webview  # noqa: E402

CHECK = r"""
(() => {
  const out = {errors: []};
  const t = (name, fn) => { try { out[name] = fn(); } catch (e) { out.errors.push(name + ": " + e); } };
  t("wizard_hidden", () => !window.Wizard.isOpen());
  t("booted", () => !!api && document.getElementById("usage-body").innerHTML.length > 0);
  t("message", () => { window.__engine({type: "message", chat_id: S.chat.id, index: 0, message: {role: "user", text: "hello there", via: "voice", audio: ["x/y.flac"]}});
                       window.__engine({type: "message", chat_id: S.chat.id, index: 1, message: {role: "assistant", kind: "speech", text: "Hi! How can I help?"}});
                       window.__engine({type: "message", chat_id: S.chat.id, index: 2, message: {role: "assistant", kind: "text", text: "dup", dup: true}});
                       return document.querySelectorAll(".bubble").length + "/" + document.querySelectorAll(".speech button.spk").length + "/" + document.querySelectorAll(".play-rec").length; });
  t("partial", () => { window.__engine({type: "partial", gen: 1, text: "live words"}); return document.getElementById("partial-bubble").textContent.includes("live words"); });
  t("prompt", () => { window.__engine({type: "prompt", prompt: {id: "p1", kind: "permission", tool: "Bash", detail: "ls -la"}});
                      window.__engine({type: "prompt", prompt: {id: "p2", kind: "question", questions: [{question: "Colour?", options: [{label: "Red"}, {label: "Blue"}]}]}});
                      return document.querySelectorAll(".prompt-card").length; });
  t("prompt_done", () => { window.__engine({type: "prompt_done", id: "p1"}); window.__engine({type: "prompt_done", id: "p2"}); return document.querySelectorAll(".prompt-card").length; });
  t("usage", () => { window.__engine({type: "usage", chat_id: S.chat.id, usage: {cost_usd: 0.0123, turns: 2, input_tokens: 1200, output_tokens: 300, context: {tokens: 40000, max: 200000, percent: 20}}});
                     return document.getElementById("usage-body").textContent.includes("0.012"); });
  t("agents", () => { window.__engine({type: "agents", tree: [{id: "a1", name: "calc", parent: null, depth: 1, status: "running", activity: "thinking", task: "17*23", messages: [], result: null, created: 0}]});
                      openPanel("agents"); return document.getElementById("agents-panel").textContent.includes("calc"); });
  t("remote", () => { window.__engine({type: "remote", remote: {enabled: false, available: false}}); return document.getElementById("rc-btn").disabled; });
  t("open_panel", () => { window.__engine({type: "ui", action: "open_panel", panel: "usage"}); return app.classList.contains("right-open"); });
  try { openPanel("files"); } catch (e) { out.errors.push("files: " + e); }
  try { openSettings(); out.settings_fields = document.querySelectorAll("#settings .field").length; document.getElementById("settings").close(); } catch (e) { out.errors.push("settings: " + e); }
  return JSON.stringify(out);
})()
"""


def main():
    api = appmain.Api()
    engine = appmain.Engine(lambda ev: None)
    events = []

    def emit(ev):
        events.append(ev)
    engine.emit = emit
    api._engine = engine
    win = webview.create_window("ui-test", url=str(ROOT / "app" / "ui" / "index.html"), js_api=api,
                                hidden=True, width=1200, height=800)
    api._window = win
    result = {}

    def run():
        engine.start()
        time.sleep(6)
        try:
            result["r"] = win.evaluate_js(CHECK)
        except Exception as e:
            result["r"] = f"evaluate failed: {e}"
        print("UI CHECK:", result["r"], flush=True)
        time.sleep(1)
        print("FILES:", win.evaluate_js('document.querySelectorAll(".fitem").length + " files, root " + document.getElementById("ws-root").textContent'), flush=True)
        # R6: Settings > "Run setup again" opens the wizard (closable, since setup was done before)
        win.evaluate_js('openSettings(); document.getElementById("set-wizard-btn").click()')
        time.sleep(1)
        again = win.evaluate_js('JSON.stringify({open: Wizard.isOpen(), step: Wizard.step(), close: !!document.querySelector("#wizard [data-act=close]"), settings_closed: !document.getElementById("settings").open})')
        win.evaluate_js('document.querySelector("#wizard [data-act=close]").click()')
        time.sleep(0.3)
        print("RUN SETUP AGAIN:", again, "closed:", win.evaluate_js("!Wizard.isOpen()"), flush=True)
        engine.shutdown()
        win.destroy()

    webview.start(run)
    os._exit(0)


# ---------------------------------------------------------------- R6: setup wizard run

def wizard_main():
    from setup_wizard import MIC_PANE, MODELS, SetupWizard

    api = appmain.Api()
    engine = appmain.Engine(lambda ev: None)
    engine.emit = lambda ev: None
    api._engine = engine
    ws = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-ws-")) / "Orchestrator"
    stt, tts = MODELS[0]["repo"], MODELS[1]["repo"]
    cached, downloads, opened, spoken, mic, listen_calls, reloads = {stt}, [], [], [], [], [], []

    def download(repo, on_progress):          # stub: no network
        downloads.append(repo)
        for i in range(1, 5):
            on_progress(i * 250, 1000)
            time.sleep(0.15)
        cached.add(repo)

    def fake_load_models():                    # no real model load needed to drive the UI
        engine.models_ready = True
        engine.emit({"type": "models_ready"})

    engine._load_models = fake_load_models
    engine.set_listening = lambda on: listen_calls.append(on) or False   # never opens the real mic
    engine.reload_models = lambda tts=False: reloads.append(tts)
    api._wizard = SetupWizard(engine, downloader=download, is_cached=lambda r: r in cached,
                              mic_status=lambda: "not_determined", opener=opened.append,
                              open_mic=lambda: mic.append("open") or True, close_mic=lambda: mic.append("close"),
                              speak=spoken.append)
    win = webview.create_window("ui-test-wizard", url=str(ROOT / "app" / "ui" / "index.html"), js_api=api,
                                hidden=True, width=1200, height=800)
    api._window = win
    checks, fails = {}, []

    def js(code):
        return win.evaluate_js(code)

    def wait_for(expr, timeout=10.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if js(expr):
                    return True
            except Exception:
                pass
            time.sleep(0.1)
        return False

    def check(name, ok, detail=""):
        checks[name] = bool(ok)
        if not ok:
            fails.append(f"{name} {detail}".strip())

    def step_is(n):
        return wait_for(f"window.Wizard && Wizard.isOpen() && Wizard.step() === {n} && !document.querySelector('#wz-next').disabled")

    def click(sel):
        js(f"document.querySelector({json.dumps(sel)}).click()")

    def run():
        try:
            engine.start()
            check("opens_on_first_run", step_is(1))
            check("progress_dots", js("document.querySelectorAll('#wizard .wz-progress i').length") == 7)
            check("no_close_on_first_run", js("!document.querySelector('#wizard [data-act=close]')"))
            click("#wz-next")
            check("step2", step_is(2))
            default = js("document.getElementById('wz-path').value")
            check("default_path", str(default).endswith("Desktop/Orchestrator"), default)
            js(f"const i = document.getElementById('wz-path'); i.value = {json.dumps(str(ws))};"
               "i.dispatchEvent(new Event('change', {bubbles: true}))")
            click("#wz-next")
            check("step3", step_is(3))
            check("workspace_made", (ws / "CLAUDE.md").is_file() and (ws / ".claude" / "agents").is_dir()
                  and (ws / ".claude" / "skills").is_dir())
            check("cwd_set", engine.settings.get("cwd") == str(ws), engine.settings.get("cwd"))
            (ws / "CLAUDE.md").write_text("edited by the user")
            click("#wz-back")                                     # Back, then Next again: nothing overwritten
            check("back", step_is(2))
            click("#wz-next")
            check("step3_again", step_is(3))
            check("not_overwritten", (ws / "CLAUDE.md").read_text() == "edited by the user")
            check("stt_cached", wait_for("document.querySelector('[data-model=stt]').dataset.status === 'done'"))
            check("tts_missing", js("document.querySelector('[data-model=tts]').dataset.status") == "missing")
            check("skip_label", js("document.getElementById('wz-next').textContent") == "Skip for now")
            click("[data-act=dl][data-id=tts]")
            check("downloading", wait_for("document.querySelector('[data-model=tts]').dataset.status === 'downloading'", 3))
            check("downloaded", wait_for("document.querySelector('[data-model=tts]').dataset.status === 'done'"))
            check("next_label", wait_for("document.getElementById('wz-next').textContent === 'Next'", 3))
            check("download_stubbed", downloads == [tts] and reloads == [True], f"{downloads} {reloads}")
            click("#wz-next")
            check("step4", step_is(4))
            check("mic_status", wait_for("document.getElementById('wz-mic').dataset.status === 'not_determined'"))
            click("[data-act=mic-settings]")
            check("mic_pane", wait_for("true") and opened == [["open", MIC_PANE]], opened)
            click("#wz-next")
            check("step5", step_is(5))
            click("#wz-voice-btn")
            check("voice_listening", wait_for("true") and _wait(lambda: api._wizard.voice.state == "listening"))
            check("hook_set", engine.utterance_hook is not None and mic == ["open"], mic)
            engine.utterance_hook("testing one two three")      # what the engine does with a transcript
            check("transcript_shown", wait_for("document.getElementById('wz-transcript').textContent.includes('testing one two three')"))
            check("reply_spoken", len(spoken) == 1 and "testing one two three" in spoken[0], spoken)
            check("not_sent_to_claude", not engine.chat["messages"])
            click("#wz-hp-yes")
            click("#wz-next")
            check("step6", step_is(6))
            vals = json.loads(js("JSON.stringify(Object.fromEntries([...document.querySelectorAll('#wizard input[data-key]')].map(i => [i.dataset.key, i.checked])))"))
            check("defaults", vals == {"mute": True, "auto_listen": True, "barge_in": True, "full_access": False,
                                       "record_voice": False, "smart_turn": False}, vals)   # mute row = "Speak replies"
            # keep the test silent and the mic closed: speak replies off, mic at launch off
            click("#wizard input[data-key=mute]")
            click("#wizard input[data-key=auto_listen]")
            click("#wz-next")
            check("step7", step_is(7))
            click("#wz-next")
            check("closed", wait_for("!Wizard.isOpen()"))
            saved = json.loads((data / "settings.json").read_text())
            want = {"setup_completed": True, "cwd": str(ws), "barge_in": True, "auto_listen": False, "mute": True,
                    "record_voice": False, "smart_turn": False, "full_access": False}
            check("saved_settings", all(saved.get(k) == v for k, v in want.items()),
                  {k: saved.get(k) for k in want})
            check("ui_settings", js("S.settings.setup_completed === true"))
            check("real_mic_never_opened", True not in listen_calls, listen_calls)
        except Exception as e:
            fails.append(f"exception: {e!r}")
        print("WIZARD CHECKS:", json.dumps(checks), flush=True)
        print("WIZARD PASS" if not fails else f"WIZARD FAIL: {fails}", flush=True)
        engine.shutdown()
        win.destroy()
        os._exit(0 if not fails else 1)

    webview.start(run)
    os._exit(1)


def _wait(cond, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


wizard_main() if WIZARD else main()
