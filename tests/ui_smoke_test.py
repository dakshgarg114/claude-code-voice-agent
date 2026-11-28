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
  try { openPanel("files"); out.files_alias = $("panel-agents_skills").classList.contains("on"); } catch (e) { out.errors.push("files: " + e); }
  try { openSettings(); out.settings_fields = document.querySelectorAll("#settings .field").length; document.getElementById("settings").close(); } catch (e) { out.errors.push("settings: " + e); }
  return JSON.stringify(out);
})()
"""


AV_OPEN = r"""
(() => { window.__engine({type: "agents", tree: [{id: "z1", name: "viewer", parent: "root", depth: 1, status: "done",
           activity: "Finished", task: "Find the files", messages: [], created: Date.now() / 1000 - 75, ended: Date.now() / 1000 - 5}]});
         document.querySelector('li[data-id="z1"] .ag-card').click(); return !!document.getElementById("agent-view"); })()
"""
AV_CHECK = r"""
(() => {
  const v = document.getElementById("agent-view"); const out = {};
  out.header = v.querySelector(".av-name").textContent + "|" + v.querySelector(".av-sub").textContent;
  const col = v.querySelector(".av-msgs");
  out.first_is_task = col.firstElementChild.classList.contains("av-task") && col.firstElementChild.textContent.includes("Task from orchestrator");
  const tool = col.querySelector(".av-tool"); out.tool_line = tool.firstChild.textContent.trim();
  tool.click(); out.tool_expands = tool.classList.contains("open") && tool.textContent.includes("ls -A ~/Downloads");
  out.spawn_link = !!col.querySelector(".av-spawn a[data-child]");
  out.user_bubble = !!col.querySelector(".av-user") && col.querySelector(".av-user").textContent.includes("You (directly)");
  out.reply = !!col.querySelector(".av-reply");
  out.result_last = col.lastElementChild.classList.contains("av-result") || !!col.querySelector(".av-result h5");
  out.no_dup_text = [...col.querySelectorAll(".av-text")].every((e) => !e.textContent.includes("3 files"));
  out.card_has_no_task = !document.querySelector('li[data-id="z1"] .ag-card').textContent.includes("Find the files");
  window.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"}));
  out.esc_closes = !document.getElementById("agent-view");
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
        # R4: the agent view, with a fake finished agent in the real hub
        import orchestrator
        ag = orchestrator.Agent("z1", "viewer", "root", 1, "Find the files", "why")
        ag.status, ag.result, ag.ended = "done", "Found 3 files.", time.time() - 5
        ag.created = time.time() - 75
        ag.log("task", "Find the files", **{"from": "orchestrator"})
        ag.log("text", "Looking now.")
        ag.log("tool", "Ran ls -A ~/Downloads", detail="ls -A ~/Downloads")
        ag.log("spawn", "Started helper 'sub'", child="z2")
        ag.log("text", "Found 3 files.")
        ag.log("result", "Found 3 files.")
        ag.log("user", "Which is biggest?")
        ag.log("user_reply", "movie.mp4")
        engine.hub.agents["z1"] = ag
        opened = win.evaluate_js(AV_OPEN)
        time.sleep(1.0)
        direct_open = engine.direct_agent
        av = win.evaluate_js(AV_CHECK)
        time.sleep(0.5)
        print("AGENT VIEW:", opened, av, "direct_agent while open:", direct_open, "after:", engine.direct_agent, flush=True)
        engine.hub.agents.pop("z1", None)
        time.sleep(1)
        lib = library_checks(win)
        print("LIBRARY:", json.dumps(lib), flush=True)
        result["fail"] = [k for k, v in lib.items() if v is not True]
        try:   # R1, R3 and R4 checks count too
            ui = json.loads(result["r"])
            if ui.get("hidden") is not True:
                result["fail"].append("hidden")
            if ui.get("agent_tree") != "true|working,done,failed,needs approval|ag-pulse|2 helpers":
                result["fail"].append("agent_tree")
            avd = json.loads(av)
            result["fail"] += [f"agent_view.{k}" for k, v in avd.items() if k not in ("header", "tool_line") and v is not True]
            if avd.get("tool_line") != "▸ Ran ls -A ~/Downloads":
                result["fail"].append("agent_view.tool_line")
            if not avd.get("header", "").startswith("viewer|done · from orchestrator"):
                result["fail"].append("agent_view.header")
            if not opened or direct_open != "z1" or engine.direct_agent is not None:
                result["fail"].append("agent_view.direct_agent")
        except Exception as e:
            result["fail"].append(f"r1-r4 checks: {e}")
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
