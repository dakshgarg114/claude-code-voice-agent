"""UI smoke test in a HIDDEN pywebview window: temp data dir, muted TTS, mic off, no audio.
Boots the real page with the real Api/Engine, then feeds synthetic engine events and checks the DOM.

  .venv/bin/python tests/ui_smoke_test.py
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
data = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(data)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
(data / "settings.json").write_text(json.dumps({"cwd": str(ROOT / "workspace-template"), "mute": True,
                                                "auto_listen": False, "model": "claude-haiku-5-5"}))
sys.argv = [sys.argv[0]]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))
import main as appmain  # noqa: E402
import webview  # noqa: E402

CHECK = r"""
(() => {
  const out = {errors: []};
  const t = (name, fn) => { try { out[name] = fn(); } catch (e) { out.errors.push(name + ": " + e); } };
  t("booted", () => !!api && document.getElementById("usage-body").innerHTML.length > 0);
  t("message", () => { window.__engine({type: "message", chat_id: S.chat.id, index: 0, message: {role: "user", text: "hello there", via: "voice", audio: ["x/y.flac"]}});
                       window.__engine({type: "message", chat_id: S.chat.id, index: 1, message: {role: "assistant", kind: "speech", text: "Hi! How can I help?"}});
                       window.__engine({type: "message", chat_id: S.chat.id, index: 2, message: {role: "assistant", kind: "text", text: "dup", dup: true}});
                       return document.querySelectorAll(".bubble").length + "/" + document.querySelectorAll(".speech button.spk").length + "/" + document.querySelectorAll(".play-rec").length; });
  t("hidden", () => { const n = document.querySelectorAll(".bubble").length;
                      window.__engine({type: "message", chat_id: S.chat.id, index: 3, message: {role: "user", text: "[agent calc finished] 391", via: "agent", hidden: true, background: true}});
                      window.__engine({type: "message", chat_id: S.chat.id, index: 4, message: {role: "assistant", kind: "text", text: "noted 391", hidden: true, background: true}});
                      return document.querySelectorAll(".bubble").length === n && !document.getElementById("messages").textContent.includes("391"); });
  t("partial", () => { window.__engine({type: "partial", gen: 1, text: "live words"}); return document.getElementById("partial-bubble").textContent.includes("live words"); });
  t("prompt", () => { window.__engine({type: "prompt", prompt: {id: "p1", kind: "permission", tool: "Bash", detail: "ls -la"}});
                      window.__engine({type: "prompt", prompt: {id: "p2", kind: "question", questions: [{question: "Colour?", options: [{label: "Red"}, {label: "Blue"}]}]}});
                      return document.querySelectorAll(".prompt-card").length; });
  t("prompt_done", () => { window.__engine({type: "prompt_done", id: "p1"}); window.__engine({type: "prompt_done", id: "p2"}); return document.querySelectorAll(".prompt-card").length; });
  t("usage", () => { window.__engine({type: "usage", chat_id: S.chat.id, usage: {cost_usd: 0.0123, turns: 2, input_tokens: 1200, output_tokens: 300, context: {tokens: 40000, max: 200000, percent: 20}}});
                     return document.getElementById("usage-body").textContent.includes("0.012"); });
  t("agents", () => { window.__engine({type: "agents", tree: [{id: "a1", name: "calc", parent: null, depth: 1, status: "running", activity: "thinking", task: "17*23", messages: [], result: null, created: 0}]});
                      openPanel("agents"); return document.getElementById("agents-panel").textContent.includes("calc"); });
  t("agent_tree", () => {   // R3: drawn tree, status colours with labels, collapse with count
    window.__engine({type: "agents", tree: [
      {id: "a1", name: "lead", parent: "root", depth: 1, status: "running", activity: "planning", task: "t", messages: [], created: 1},
      {id: "a2", name: "kid1", parent: "a1", depth: 2, status: "done", activity: "Finished", task: "t", messages: [], created: 2},
      {id: "a3", name: "kid2", parent: "a1", depth: 2, status: "error", activity: "boom", task: "t", messages: [], created: 3},
      {id: "a4", name: "asker", parent: "root", depth: 1, status: "waiting_approval", activity: "Waiting for your approval", task: "t", messages: [], created: 4}]});
    const p = document.getElementById("agents-panel");
    const nested = !!p.querySelector('li[data-id="a1"] > ul > li[data-id="a2"]');
    const labels = ["a1", "a2", "a3", "a4"].map((id) => p.querySelector(`li[data-id="${id}"] .ag-status`).textContent).join(",");
    const pulse = getComputedStyle(p.querySelector('li[data-id="a1"] .ag-dot')).animationName;
    p.querySelector('li[data-id="a1"] .ag-caret').click();
    const p2 = document.getElementById("agents-panel");
    const coll = p2.querySelector('li[data-id="a1"]').classList.contains("collapsed") && p2.querySelector('li[data-id="a1"] .ag-count').textContent;
    p2.querySelector('li[data-id="a1"] .ag-caret').click();
    return [nested, labels, pulse, coll].join("|");
  });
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
        engine.shutdown()
        win.destroy()

    webview.start(run)
    os._exit(0)


main()
