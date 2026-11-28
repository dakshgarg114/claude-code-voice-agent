"""UI smoke test in a HIDDEN pywebview window: temp data dir, muted TTS, mic off, no audio.
Boots the real page with the real Api/Engine, then feeds synthetic engine events and checks the DOM.

  .venv/bin/python tests/ui_smoke_test.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
data = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(data)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
ws = data / "workspace"          # a COPY of the template: the test creates files in it
shutil.copytree(ROOT / "workspace-template", ws)
(data / "settings.json").write_text(json.dumps({"cwd": str(ws), "mute": True,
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
  try { openPanel("files"); out.files_alias = $("panel-agents_skills").classList.contains("on"); } catch (e) { out.errors.push("files: " + e); }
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
        lib = library_checks(win)
        print("LIBRARY:", json.dumps(lib), flush=True)
        result["fail"] = [k for k, v in lib.items() if v is not True]
        engine.shutdown()
        win.destroy()

    webview.start(run)
    try:
        errors = json.loads(result.get("r") or "{}").get("errors", ["no result"])
    except ValueError:
        errors = [str(result.get("r"))]
    if result.get("fail") or errors:
        print("FAILED:", result.get("fail"), errors, flush=True)
        os._exit(1)
    print("UI SMOKE OK", flush=True)
    os._exit(0)


def library_checks(win):
    """R5: the Agents & Skills panel lists the template's agents and skills, and its New form,
    Disable and Start agent work against the temp workspace."""
    js = win.evaluate_js
    out = {}
    js('openPanel("agents_skills")')
    time.sleep(1)
    names = lambda: js('[...document.querySelectorAll("#library-panel .lib-item")].map(e => e.dataset.id).join(",")')
    out["tab_label"] = js('document.querySelector(\'.rtab[data-panel="agents_skills"]\').textContent') == "Agents & Skills"
    out["no_files_tab"] = js('!document.querySelector(\'.rtab[data-panel="files"]\') && !document.getElementById("panel-files")')
    out["agents"] = names() == "coder,researcher,reviewer"
    out["agent_tools"] = "tools: Read, Edit, Write, Bash, Grep, Glob" in js('document.querySelector("#library-panel .lib-item").textContent')
    js('document.querySelector(\'.lib-tab[data-tab="skills"]\').click()')
    time.sleep(0.3)
    out["skills"] = names() == "delegate-task,status-report"
    # New skill through the form
    js('document.getElementById("lib-new").click()')
    js('document.getElementById("lib-f-name").value = "Smoke Skill"; document.getElementById("lib-f-desc").value = "A test skill."; '
       'document.getElementById("lib-f-inst").value = "Do the thing."; document.getElementById("lib-f-ok").click()')
    time.sleep(1)
    out["create_skill"] = (ws / ".claude/skills/smoke-skill/SKILL.md").is_file() and "smoke-skill" in names()
    out["editor_open"] = "name: smoke-skill" in (js('(document.getElementById("lib-editor") || {}).value || ""') or "")
    # disable it -> greyed, still listed
    js('document.querySelector(\'[data-act="toggle"]\').click()')
    time.sleep(1)
    out["disable"] = (ws / ".claude/skills/disabled/smoke-skill/SKILL.md.disabled").is_file() and \
        js('!!document.querySelector(\'.lib-item.off[data-id="smoke-skill"]\')')
    # Start agent on an agent type (spawn_from_ui may not exist on this branch's hub; either way no crash)
    js('document.querySelector(\'.lib-tab[data-tab="agents"]\').click()')
    time.sleep(0.3)
    js('document.querySelector(\'.lib-item[data-id="researcher"] .lib-head\').click()')
    time.sleep(0.7)
    js('document.querySelector(\'[data-act="start"]\').click()')
    out["start_input"] = js('!!document.getElementById("lib-task")')
    out["template_untouched"] = not (ROOT / "workspace-template/.claude/skills/smoke-skill").exists()
    return out


main()
