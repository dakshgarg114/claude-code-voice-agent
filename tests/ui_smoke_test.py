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
import shutil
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
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(data / "claude-projects")   # R7 never touches ~/.claude
if WIZARD:
    # no truthy setup_completed -> the wizard opens; cwd is a temp folder (never the live workspace)
    start_ws = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-ws0-"))
    (data / "settings.json").write_text(json.dumps({"cwd": str(start_ws), "mute": True, "auto_listen": False,
                                                    "model": "claude-haiku-5-5", "setup_completed": False}))
else:
    ws = data / "workspace"          # a COPY of the template: the test creates files in it
    shutil.copytree(ROOT / "workspace-template", ws)
    (data / "settings.json").write_text(json.dumps({"cwd": str(ws), "mute": True, "auto_listen": False,
                                                    "model": "claude-haiku-5-5", "setup_completed": True}))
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


R4_JS = r"""
(() => {
  const out = {};
  const t = (name, fn) => { try { out[name] = fn(); } catch (e) { out[name] = "ERR " + e; } };
  // 4.3/4.4: confirm popup with custom buttons, app notes, paused + interrupted tree states
  t("confirm_card", () => { window.__engine({type: "prompt", prompt: {id: "c9", kind: "confirm", title: "worker was interrupted",
        detail: "worker was interrupted. Continue from where it left off?", yes: "Continue", no: "Discard"}});
      const c = document.querySelector('.prompt-card[data-kind="confirm"]');
      const ok = !!c && c.textContent.includes("Continue") && c.textContent.includes("Discard") && c.textContent.includes("was interrupted");
      window.__engine({type: "prompt_done", id: "c9"}); return ok && !document.querySelector('.prompt-card[data-kind="confirm"]'); });
  t("app_note", () => { window.__engine({type: "message", chat_id: S.chat.id, index: 50, message: {role: "app", kind: "limit", text: "coder paused: usage limit, resets 7:30pm."}});
      const n = [...document.querySelectorAll(".app-note.limit")].pop(); return !!n && n.textContent.includes("resets 7:30pm"); });
  t("paused_state", () => { const p = document.getElementById("agents-panel");
      const li = p.querySelector('li[data-id="r1"]'); return li.querySelector(".ag-status").textContent + "|" + li.querySelector(".ag-card").classList.contains("paused"); });
  t("interrupted_state", () => document.querySelector('#agents-panel li[data-id="r2"] .ag-status').textContent);
  // 4.5: Usage panel window section
  t("usage_window", () => { window.__engine({type: "usage_window", window: {active: true, start: Date.now() / 1000 - 3600, reset: Date.now() / 1000 + 4 * 3600, source: "warmup", warmed_at: Date.now() / 1000 - 3600}});
      const u = document.getElementById("usage-window").textContent; return u.includes("Next reset") && u.includes("warm-up"); });
  t("settings_toggles", () => ["set-autoapprove", "set-autoresume", "set-warmup"].every((id) => !!document.getElementById(id)));
  // 4.6: full tree
  t("full_btn", () => { const b = document.querySelector("#agents-panel [data-full]"); b.click(); return !!document.getElementById("full-tree"); });
  t("full_nodes", () => { const f = document.getElementById("full-tree");
      const internal = f.querySelector('li[data-id="r1#toolu_x1"]');
      return [!!f.querySelector('li[data-id="r1"] > ul > li[data-id="r1#toolu_x1"]'), !!internal && internal.textContent.includes("internal"),
              internal && internal.querySelector(".ag-status").textContent, !!f.querySelector('li[data-id="r3"]'),
              f.querySelector(".ft-stats").textContent].join("|"); });
  // 4.7: Schedules tab
  t("schedules_tab", () => { window.__engine({type: "schedules", schedules: [
        {id: "s1", kind: "reminder", text: "call Sam", at: Date.now() / 1000 + 3600, next: Date.now() / 1000 + 3600, when: "today 5pm", paused: false, done: false},
        {id: "s2", kind: "task", text: "check my inbox", cron: "0 9 * * 1-5", next: Date.now() / 1000 + 86400, when: "weekdays at 9am", paused: true, done: false, notify: true}]});
      openPanel("schedules");
      const p = document.getElementById("schedules-panel");
      const items = p.querySelectorAll(".sc-item");
      const s2 = p.querySelector('[data-id="s2"]');
      const ok = items.length === 2 && s2.classList.contains("paused") && s2.textContent.includes("Resume") && s2.textContent.includes("weekdays at 9am")
        && p.querySelector('[data-id="s1"]').textContent.includes("Pause") && !!p.querySelector('[data-id="s1"] [data-a="delete"]');
      p.querySelector('[data-id="s1"] [data-a="edit"]').click();
      const editing = !!p.querySelector('[data-id="s1"] input[data-f="text"]') && !!p.querySelector('[data-id="s1"] input[type="datetime-local"]');
      p.querySelector('[data-id="s1"] [data-a="cancel"]').click();
      openPanel("agents");
      return ok && editing; });
  t("internal_open", () => { document.querySelector('#full-tree [data-open="r1#toolu_x1"]').click(); return !!document.getElementById("agent-view"); });
  return JSON.stringify(out);
})()
"""
R4_JS2 = r"""
(() => {
  const out = {};
  const v = document.getElementById("agent-view");
  out.internal_view = !!v && v.querySelector(".av-sub").textContent.includes("internal sub-agent of lead")
    && v.querySelector(".av-msgs").textContent.includes("Counting the files") && v.querySelector(".av-msgs").textContent.includes("7 files")
    && v.querySelector(".av-foot .av-col").style.display === "none";
  window.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"}));
  out.esc_view_first = !document.getElementById("agent-view") && !!document.getElementById("full-tree");
  window.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"}));
  out.esc_tree = !document.getElementById("full-tree");
  return JSON.stringify(out);
})()
"""


def update_ui_checks(win, engine):
    """7.3: the update banner, What's new, Later, Skip and Settings > General > Updates (synthetic events:
    nothing contacts GitHub; this is CVA Dev, so Update explains how dev builds update)."""
    js = win.evaluate_js
    out = {}
    st = engine.update_status()
    st.update(latest="9.9.0", available=True, skipped=False, notes="## New\n\n- **Faster** things", size=600000000,
              checked_at=time.time() - 120, installable=True)
    js(f"window.__engine({json.dumps({'type': 'update', 'update': st})})")
    time.sleep(0.2)
    r = json.loads(js('JSON.stringify({bar: !document.getElementById("update-bar").hidden, text: document.getElementById("update-text").textContent,'
                      ' go: document.getElementById("update-go").textContent, info: document.getElementById("set-update-info").textContent,'
                      ' note: document.getElementById("set-update-note").textContent, auto: document.getElementById("set-update-auto").checked})'))
    out["7.3 banner: 'CVA 9.9.0 is available' with What's new / Update / Later"] = r["bar"] and "CVA 9.9.0 is available" in r["text"] and "600 MB" in r["text"]
    out["7.3 settings: current version, latest and last check"] = (f"CVA {st['current']}" in r["info"] and "9.9.0" in r["info"]
                                                                  and "2 min ago" in r["info"] and r["auto"] is True)
    out["7.3 CVA Dev: Update explains that dev builds update from source"] = r["go"] == "How to update" and "from source" in r["note"]
    js('document.getElementById("update-notes").click()')
    time.sleep(0.2)
    r = json.loads(js('JSON.stringify({open: document.getElementById("update-dlg").open, title: document.getElementById("update-dlg-title").textContent,'
                      ' html: document.getElementById("update-dlg-notes").innerHTML})'))
    out["7.3 What's new shows the release notes"] = r["open"] and "9.9.0" in r["title"] and "<b>Faster</b>" in r["html"]
    js('document.getElementById("update-dlg-close").click(); document.getElementById("update-later").click()')
    time.sleep(0.2)
    out["7.3 Later hides the banner"] = js('document.getElementById("update-bar").hidden') is True
    st["job"] = {"phase": "downloading", "progress": 0.42, "version": "9.9.0"}
    js(f"window.__engine({json.dumps({'type': 'update', 'update': st})})")
    time.sleep(0.2)
    r = json.loads(js('JSON.stringify({bar: !document.getElementById("update-bar").hidden, text: document.getElementById("update-text").textContent,'
                      ' w: document.getElementById("update-prog-fill").style.width, go: document.getElementById("update-go").hidden})'))
    out["7.3 download progress shows in the banner"] = r["bar"] and "42%" in r["text"] and r["w"] == "42%" and r["go"]
    st["job"] = {"phase": "error", "error": "CVA.app.zip doesn't match its SHA-256", "version": "9.9.0"}
    js(f"window.__engine({json.dumps({'type': 'update', 'update': st})})")
    time.sleep(0.2)
    r = json.loads(js('JSON.stringify({text: document.getElementById("update-text").textContent, page: !document.getElementById("update-page").hidden,'
                      ' err: document.getElementById("update-bar").classList.contains("err")})'))
    out["7.3 an error is shown with 'Open the release page'"] = "SHA-256" in r["text"] and r["page"] and r["err"]
    js('document.getElementById("update-later").click()')
    st["job"] = {"phase": "idle"}
    js(f"window.__engine({json.dumps({'type': 'update', 'update': st})})")
    js('document.getElementById("update-notes").click()')
    time.sleep(0.2)
    js('document.getElementById("update-dlg-skip").click()')
    time.sleep(1.0)
    out["7.3 Skip this version is saved"] = engine.settings.get("update_skip") == "9.9.0" and js('document.getElementById("update-bar").hidden') is True
    js('document.getElementById("set-update-auto").checked = false; document.getElementById("set-update-auto").dispatchEvent(new Event("change"))')
    time.sleep(0.8)
    out["7.3 the automatic-check switch is saved"] = engine.settings.get("update_auto") is False
    engine.update_settings({"update_skip": None, "update_auto": True})
    return out


def round4_checks(win, engine):
    import orchestrator
    hub = engine.hub
    lead = orchestrator.Agent("r1", "lead", "root", 1, "Lead task", "why")
    lead.status, lead.activity, lead.paused = "paused", "paused: limit, resets 7:30pm", {"reset": time.time() + 600}
    lead.log("tool", "Started sub-agent: count files", sub_start="toolu_x1", subagent_type="Explore", prompt="count the files")
    lead.log("text", "Counting the files now.", sub="toolu_x1")
    lead.log("sub_done", "There are 7 files.", sub="toolu_x1", status="completed")
    stuck = orchestrator.Agent("r2", "stuck", "root", 1, "t", "w")
    stuck.status = "interrupted"
    kid = orchestrator.Agent("r3", "kid", "r1", 2, "t", "w")
    kid.status = "running"
    for a in (lead, stuck, kid):
        hub.agents[a.id] = a
    win.evaluate_js(f"window.__engine({json.dumps({'type': 'agents', 'tree': hub.tree()})})")
    time.sleep(0.5)
    win.evaluate_js('openPanel("agents")')
    time.sleep(0.3)
    r = json.loads(win.evaluate_js(R4_JS))
    time.sleep(1.0)
    r.update(json.loads(win.evaluate_js(R4_JS2)))
    for a in ("r1", "r2", "r3"):
        hub.agents.pop(a, None)
    win.evaluate_js(f"window.__engine({json.dumps({'type': 'agents', 'tree': hub.tree()})})")
    expect = {"paused_state": "paused: limit|true", "interrupted_state": "interrupted",
              "full_nodes": "true|true|done|true|3 helpers · 1 internal sub-agent · 3 active"}
    return {k: (v == expect[k]) if k in expect else v for k, v in r.items()}, r


R5_CHATS_JS = r"""
(() => {
  const out = {};
  const cur = S.chat.id;
  const fake = [{id: "cx", title: "Tests chat", updated: 3, cwd: "/tmp"}, {id: "cy", title: "Notes chat", updated: 2, cwd: "/tmp"},
                {id: "cz", title: "Ask chat", updated: 1, cwd: "/tmp"}];
  window.__engine({type: "chats", chats: fake});
  window.__engine({type: "chat_activity", chat_id: "cx", busy: true, unread: 0, activity: "Running the tests", prompts: 0, failed: false, waiting: false});
  window.__engine({type: "chat_activity", chat_id: "cy", busy: false, unread: 3, activity: "Done: 3 notes", prompts: 0, failed: false, waiting: false});
  window.__engine({type: "chat_activity", chat_id: "cz", busy: true, unread: 1, activity: "Waiting for your answer", prompts: 1, failed: false, waiting: false});
  const row = (id) => document.querySelector(`.chat-item[data-chat="${id}"]`);
  out.green_dot = !!row("cx").querySelector(".ci-dot.busy") && !row("cy").querySelector(".ci-dot.busy");
  out.status_line = row("cx").querySelector(".ci-status").textContent === "Running the tests";
  out.unread_badge = (row("cy").querySelector(".ci-badge") || {}).textContent === "3";
  out.prompt_badge = !!row("cz").querySelector(".ci-badge.alert");
  out.stop_button = !!row("cx").querySelector(".ci-stop") && !row("cy").querySelector(".ci-stop");
  out.shortcut_hint = (row("cx").querySelector(".ci-key") || {}).textContent === "⌘1";
  window.__engine({type: "toast", chat_id: "cy", title: "Notes chat", text: "Finished: 3 notes", failed: false});
  out.toast = !!document.querySelector("#toasts .toast") && document.querySelector("#toasts .toast b").textContent === "Notes chat";
  window.__engine({type: "toast", chat_id: cur, title: "x", text: "y"});
  out.no_toast_for_current = document.querySelectorAll("#toasts .toast").length === 1;
  // a background chat's popup doesn't show on this chat
  const before = PROMPTS.length;
  window.__engine({type: "prompt", chat_id: "cz", prompt: {id: "pz", kind: "permission", tool: "Bash", label: "Run ls", chat_id: "cz"}});
  out.bg_prompt_hidden = PROMPTS.length === before;
  // a background chat's turn_done doesn't clear this chat's typing state
  S.busy = true;
  window.__engine({type: "turn_done", chat_id: "cy", took: 1});
  out.bg_turn_done_ignored = S.busy === true;
  S.busy = false;
  // shortcuts: Cmd+2 opens the 2nd chat, Cmd+] the next one
  const real = openChatById; window.__opened = [];
  openChatById = (id) => window.__opened.push(id);
  document.dispatchEvent(new KeyboardEvent("keydown", {key: "2", metaKey: true, bubbles: true}));
  document.dispatchEvent(new KeyboardEvent("keydown", {key: "]", metaKey: true, bubbles: true}));
  openChatById = real;
  out.shortcuts = window.__opened.join(",") === "cy,cx";
  // per-chat draft
  input.value = "half-typed for this chat"; saveChatView();
  const keep = S.chat; S.chat = {id: "cy", title: "Notes chat", messages: []}; restoreChatView();
  const other = input.value;
  S.chat = keep; restoreChatView();
  out.drafts = other === "" && input.value === "half-typed for this chat";
  input.value = ""; saveChatView();
  // the Agents panel only shows this chat's helpers
  window.__engine({type: "agents", tree: [{id: "q1", name: "mine", parent: "root", depth: 1, status: "running", activity: "x", chat_id: cur, messages: [], internal: []},
                                        {id: "q2", name: "theirs", parent: "root", depth: 1, status: "running", activity: "x", chat_id: "cx", messages: [], internal: []}]});
  out.agents_filtered = window.AGENTS.length === 1 && window.AGENTS[0].name === "mine";
  window.__engine({type: "agents", tree: []});
  window.__engine({type: "chats", chats: []});
  // 5.6: model picker + slash commands
  window.__engine({type: "cli_info", commands: [{name: "compact", description: "c", hint: "[focus]", builtin: true},
                   {name: "config", description: "interactive", hint: "", builtin: true}, {name: "my-review", description: "Review the diff", hint: ""}],
                   models: [{value: "default", label: "Default (recommended)"}, {value: "sonnet", label: "Sonnet 5.5"}, {value: "haiku", label: "Haiku 5.5"}]});
  window.__engine({type: "chat_model", chat_id: cur, model: "sonnet", label: "Sonnet 5.5"});
  out.model_chip = document.getElementById("model-chip-name").textContent === "Sonnet 5.5";
  document.getElementById("model-chip").click();
  const items = [...document.querySelectorAll("#model-menu [data-model]")];
  out.model_menu = items.length === 3 && items.find((b) => b.dataset.model === "sonnet").classList.contains("on");
  closeMenus();
  input.value = "/"; input.dispatchEvent(new Event("input"));
  const names = [...document.querySelectorAll("#slash-menu .pm-item b")].map((b) => b.firstChild.textContent);
  out.slash_menu = document.getElementById("slash-menu").classList.contains("open") && names.includes("/compact")
    && names.includes("/clear") && names.includes("/context") && names.includes("/usage") && names.includes("/model")
    && names.includes("/my-review") && !names.includes("/config");
  input.value = "/comp"; input.dispatchEvent(new Event("input"));
  input.dispatchEvent(new KeyboardEvent("keydown", {key: "Tab", bubbles: true}));
  out.slash_complete = input.value === "/compact ";
  input.value = ""; input.dispatchEvent(new Event("input"));
  out.slash_closed = !document.getElementById("slash-menu").classList.contains("open");
  // 5.7: readable tool activity
  const base = S.chat.messages.length;
  const send = (m) => window.__engine({type: "message", chat_id: cur, message: m, index: S.chat.messages.length});
  send({role: "user", text: "check the repo"});
  send({role: "assistant", kind: "tool", text: "Terminal: List files", icon: "term", group: "command", tool_id: "a", input: '{"command": "ls"}'});
  send({role: "assistant", kind: "tool", text: "Terminal: Run tests", icon: "term", group: "command", tool_id: "b", input: '{"command": "pytest"}'});
  send({role: "assistant", kind: "tool", text: "Terminal: Show status", icon: "term", group: "command", tool_id: "c", input: '{"command": "git status"}'});
  const box = [...document.querySelectorAll(".tgroup")].pop();
  out.tools_grouped = !!box && box.querySelectorAll(".tl").length === 3 && box.querySelector(".tg-sum").textContent === "Ran 3 commands"
    && box.classList.contains("multi") && !box.classList.contains("open");
  box.querySelector(".tg-head").click();
  out.group_expands = box.classList.contains("open");
  const idx = base + 2;
  const upd = {...S.chat.messages[idx], output: "FAILED test_x", error: true, done: true};
  window.__engine({type: "message_update", chat_id: cur, index: idx, message: upd});
  const trow = box.querySelector(`.tl[data-mi="${idx}"]`);
  out.error_state = trow.classList.contains("err") && !!trow.querySelector(".tl-state.err") && box.querySelector(".tg-sum").textContent.includes("1 failed");
  trow.querySelector(".tl-row").click();
  out.details = trow.classList.contains("open") && trow.querySelector(".tl-detail").textContent.includes("pytest")
    && trow.querySelector(".tl-detail pre.out").textContent === "FAILED test_x" && box.classList.contains("open");
  out.icon = !!trow.querySelector(".tl-row svg");
  send({role: "assistant", kind: "refused", text: "Write file notes.md"});
  const nots = [...document.querySelectorAll(".notice")];
  out.refused_notice = nots.length > 0 && nots.pop().textContent.includes("Not allowed: Write file notes.md");
  send({role: "app", kind: "interrupted", text: "Interrupted"});
  out.interrupted_notice = !!document.querySelector(".app-note.interrupted");
  send({role: "assistant", kind: "tool", text: "Read file a.py", icon: "file", group: "read", tool_id: "d", input: "{}"});
  const solo = [...document.querySelectorAll(".tgroup")].pop();
  out.single_tool_no_header = solo !== box && !solo.classList.contains("multi");
  document.querySelectorAll("#toasts .toast").forEach((t) => t.remove());
  return JSON.stringify(out);
})()
"""


R5_SETTINGS_JS = r"""
(() => {
  const out = {};
  openSettings("general");
  const vis = () => [...document.querySelectorAll("#settings .dlg-body [data-tab]")].filter((f) => !f.classList.contains("off-tab") && f.offsetParent !== null);
  const has = (id) => vis().some((f) => f.querySelector("#" + id));
  out.tabs = [...document.querySelectorAll("#stabs [data-stab]")].map((b) => b.textContent).join("|") === "General|Audio|Models|Recording|Permissions & Security|Tools|Context|Advanced|Feedback|About";   // 8.1: Context, 9.3: About, 10.3: Models, 10.7: Feedback
  out.general = has("set-speak") && has("set-mode") && has("set-folder") && !has("set-barge");
  showSettingsTab("audio");
  out.audio = has("set-barge") && has("set-aec") && has("set-silence") && has("set-smart") && has("set-live") && has("set-noise") && has("set-devices") && !has("set-speak");
  showSettingsTab("recording");
  out.recording = has("set-keep") && vis().length === 1;
  showSettingsTab("permissions");
  out.permissions = has("set-full") && has("set-autoapprove") && has("set-maxagents") && has("set-maxdepth") && has("set-phone") && has("set-phone-net");   // 6.5: LAN switch -> Who can connect
  showSettingsTab("advanced");
  out.advanced = has("set-warmup") && has("set-autoresume") && has("set-unload") && has("set-maxchats");
  return JSON.stringify(out);
})()
"""

R5_TOOLS_JS = r"""
(() => {
  const out = {};
  showSettingsTab("tools");
  return "ok";
})()
"""

R5_TOOLS_JS2 = r"""
(() => {
  const out = {};
  const rows = [...document.querySelectorAll("#tools-panel .tp-row[data-tool]")].map((r) => r.dataset.tool);
  out.builtin_listed = ["Bash", "Read", "Edit", "Write", "Grep", "Glob", "WebSearch", "WebFetch", "Task"].every((t) => rows.includes(t));
  const grep = document.querySelector('#tools-panel .tp-row[data-tool="Grep"]');
  out.grep_always = grep && grep.textContent.includes("Always allowed") && grep.querySelector("[data-ton]").checked;
  const bash = document.querySelector('#tools-panel .tp-row[data-tool="Bash"]');
  out.bash_asks = !!bash && !!bash.querySelector("[data-perm]");
  window.__engine({type: "tools", tools: {...TOOLS, mcp: [
    {name: "kokoro-tts", label: "Voice (kokoro-tts)", status: "connected", builtin: true, enabled: true, tools: ["speak", "stop"], tool_labels: ["Speak", "Stop speaking"]},
    {name: "mail", label: "mail", status: "needs-auth", scope: "user", enabled: true, tools: []},
    {name: "github", label: "github", status: "failed", scope: "user", enabled: false, error: "spawn ENOENT", tools: ["create_issue"], tool_labels: ["Github › create issue"]}]}});
  const servers = [...document.querySelectorAll("#tools-panel .tp-server")];
  out.mcp_listed = servers.length === 3 && servers[0].textContent.includes("connected") && servers[1].textContent.includes("needs-auth")
    && servers[2].textContent.includes("failed") && servers[2].textContent.includes("spawn ENOENT");
  out.mcp_toggles = !servers[0].querySelector("[data-mon]") && servers[1].querySelector("[data-mon]").checked && !servers[2].querySelector("[data-mon]").checked;
  out.mcp_tools = servers[2].querySelector("details").textContent.includes("Github › create issue");
  return JSON.stringify(out);
})()
"""


R6_SETTINGS_OPEN_JS = r"""
(() => {
  const out = {};
  const dlg = document.getElementById("settings");
  const vis = () => [...document.querySelectorAll("#settings .dlg-body [data-tab]")].filter((f) => !f.classList.contains("off-tab") && f.offsetParent !== null);
  const onTab = () => (document.querySelector("#stabs button.on") || {}).dataset;
  if (dlg.open) dlg.close();
  try { localStorage.removeItem("cva-settings-tab"); } catch (e) {}
  SET_TAB = "general";
  document.getElementById("settings-btn").click();            // the real button (passes a click Event)
  out.first_open_general = dlg.open && vis().length > 0 && onTab() && onTab().stab === "general";
  showSettingsTab("audio");
  dlg.close();
  document.getElementById("settings-btn").click();
  out.reopen_last_tab = dlg.open && onTab().stab === "audio" && vis().some((f) => f.querySelector("#set-barge"));
  dlg.close();
  openSettings(new MouseEvent("click"));                        // any non-tab argument falls back
  out.event_arg_safe = vis().length > 0;
  dlg.close();
  openSettings("bogus");
  out.bogus_tab_safe = vis().length > 0 && onTab().stab === "audio";
  showSettingsTab("general");
  dlg.close();
  return JSON.stringify(out);
})()
"""


R6_CONTROLS_JS = r"""
(() => {
  const out = {};
  openSettings("general");
  const sels = [...document.querySelectorAll("#settings .dlg-body select")];
  out.no_native_selects = sels.length >= 7 && sels.every((x) => x.classList.contains("enhanced") && getComputedStyle(x).display === "none");
  const mode = document.getElementById("set-mode").nextElementSibling;
  const mb = [...mode.querySelectorAll("button")];
  out.mode_segmented = mode.classList.contains("seg") && mb.length === 2 && mb[0].textContent.includes("🎙") && mb[0].textContent.includes("Voice")
    && mb[1].textContent.includes("⌨") && mb[1].textContent.includes("Typing") && mb[0].classList.contains("on") && mb[0].getAttribute("aria-checked") === "true"
    && mb[0].offsetParent !== null;
  showSettingsTab("audio");
  const aec = document.getElementById("set-aec").nextElementSibling;
  out.aec_segmented = aec.classList.contains("seg") && aec.querySelectorAll("button").length === 3;
  aec.querySelector('[data-v="gate"]').click();
  showSettingsTab("advanced");
  const un = document.getElementById("set-unload").nextElementSibling;
  out.unload_menu = un.classList.contains("cselect") && un.querySelector(".cs-list").hidden;
  un.querySelector(".cs-btn").click();
  out.menu_opens = !un.querySelector(".cs-list").hidden && un.querySelectorAll(".cs-opt").length >= 8;
  un.querySelector('.cs-opt[data-v="5"]').click();
  out.menu_closes = un.querySelector(".cs-list").hidden && un.querySelector(".cs-val").textContent === "5 minutes";
  // programmatic value changes are mirrored
  document.getElementById("set-maxchats").value = "6";
  out.mirror_value = document.getElementById("set-maxchats").nextElementSibling.querySelector(".cs-val").textContent === "6";
  document.getElementById("set-maxchats").value = String(S.settings.max_running_chats || 3);
  const ma = document.getElementById("set-maxagents");
  ma.add(new Option("7", "7")); ma.value = "7";
  out.mirror_added_option = ma.nextElementSibling.querySelector(".cs-val").textContent === "7";
  return JSON.stringify(out);
})()
"""


def round6_checks(win, engine):
    try:
        out = json.loads(win.evaluate_js(R6_SETTINGS_OPEN_JS))
        out.update(json.loads(win.evaluate_js(R6_CONTROLS_JS)))
        time.sleep(1.0)
        out["aec_saved"] = engine.settings.get("aec_mode") == "gate"
        out["unload_saved"] = engine.settings.get("unload_models_min") == 5
        win.evaluate_js('document.getElementById("settings").close(); save({aec_mode: "auto", unload_models_min: 15})')
        time.sleep(1.0)
        win.evaluate_js('openSettings("general")')
        time.sleep(0.5)
        out["mirror_after_fill"] = win.evaluate_js('document.getElementById("set-aec").nextElementSibling.querySelector(".on").dataset.v === "auto"')
        win.evaluate_js('document.querySelector("#set-mode + .seg [data-v=typing]").click()')
        time.sleep(1.0)
        out["mode_typing_saved"] = engine.settings.get("mode") == "typing"
        win.evaluate_js('document.querySelector("#set-mode + .seg [data-v=voice]").click()')
        time.sleep(1.0)
        out["mode_voice_back"] = engine.settings.get("mode") == "voice" and win.evaluate_js('document.querySelector("#set-mode + .seg [data-v=voice]").classList.contains("on")')
        win.evaluate_js('showSettingsTab("tools")')
        time.sleep(1.5)
        out["tools_perm_segmented"] = win.evaluate_js('(() => { const b = document.querySelector(\'#tools-panel .tp-row[data-tool="Bash"] select.tp-perm\'); return !!b && b.nextElementSibling.classList.contains("seg") && b.nextElementSibling.querySelectorAll("button").length === 2; })()')
        # 6.5: Who can connect (segmented), LAN warning, secure address + QR buttons
        win.evaluate_js('showSettingsTab("permissions")')
        time.sleep(0.6)
        out["phone_net_segmented"] = win.evaluate_js('(() => { const s = document.getElementById("set-phone-net"); const g = s.nextElementSibling; return g.classList.contains("seg") && [...g.querySelectorAll("button")].map(b => b.dataset.v).join(",") === "local,tailscale,lan"; })()')
        out["phone_https_button"] = win.evaluate_js('!!document.getElementById("set-phone-https") && document.getElementById("set-phone-https").textContent.includes("Tailscale") && !!document.getElementById("set-phone-qr")')
        out["lan_warning_hidden"] = win.evaluate_js('document.getElementById("set-phone-lan-warn").hidden === true')
        win.evaluate_js('document.querySelector("#set-phone-net + .seg [data-v=local]").click()')
        time.sleep(1.0)
        out["phone_net_saved"] = engine.settings.get("phone_network") == "local" and engine.settings.get("phone_lan") is False
        engine.update_settings({"phone_network": "lan"})
        win.evaluate_js('S.settings.phone_network = "lan"; window.__fakePhone = true; api.phone_info = async () => ({enabled: true, lan: true, network: "lan", url: "http://127.0.0.1:1/?token=t", lan_url: "http://192.168.1.2:1/?token=t", note: "LAN: anyone"}); fillPhone()')
        time.sleep(0.6)
        out["lan_warning_shown"] = win.evaluate_js('document.getElementById("set-phone-lan-warn").hidden === false && document.getElementById("set-phone-url").textContent.includes("LAN:")')
        engine.update_settings({"phone_network": "tailscale"})
        # 6.8: Screen control toggle, warning and the permission rows (permissions stubbed: no real check)
        out["screen_off_layout"] = win.evaluate_js('!!document.getElementById("set-screen") && document.getElementById("set-screen-warn").hidden && document.getElementById("set-screen-perms").hidden')
        win.evaluate_js('api.screen_permissions = async () => ({screen_recording: false, accessibility: true}); save({screen_control: true}).then(fillScreen)')
        time.sleep(1.0)
        out["screen_on_layout"] = win.evaluate_js('!document.getElementById("set-screen-warn").hidden && !document.getElementById("set-screen-perms").hidden && document.getElementById("set-screen-perm-text").textContent.includes("Screen Recording: not allowed") && !!document.getElementById("set-open-screen") && !!document.getElementById("set-open-ax")')
        out["screen_saved"] = engine.settings.get("screen_control") is True
        win.evaluate_js('save({screen_control: false}).then(fillScreen)')
        time.sleep(0.8)
        out["screen_off_again"] = engine.settings.get("screen_control") is False and win.evaluate_js('document.getElementById("set-screen-warn").hidden')
        win.evaluate_js('showSettingsTab("general"); document.getElementById("settings").close()')
        return out
    except Exception as e:
        return {"js_error": str(e)[:300]}


def round10_checks(win, engine, api=None):
    """10.3 Models tab (10.4-10.7 add their checks here too). The engine's model methods are stubbed."""
    out = {}
    js = win.evaluate_js
    calls = []
    P, W = "mlx-community/parakeet-tdt-0.6b-v2", "mlx-community/whisper-tiny.en-mlx"
    import stt_models
    ov = {"active": P, "loaded": True, "switching": False, "test": None, "disk": 2_545_000_000,
          "installed": [{**stt_models.describe(P), "size": 2_471_000_000, "active": True, "installed": True},
                        {**stt_models.describe(W), "size": 74_000_000, "active": False, "installed": True}],
          "recommended": [{**m, "installed": m["repo"] == P, "active": m["repo"] == P} for m in stt_models.CATALOG],
          "downloads": {"mlx-community/whisper-large-v3-turbo": {"repo": "mlx-community/whisper-large-v3-turbo",
                        "status": "downloading", "done": 400_000_000, "total": 1_600_000_000, "error": None}}}
    saved = {k: getattr(engine, k) for k in ("stt_models_overview", "use_stt_model", "delete_stt_model",
                                             "search_stt_models", "cancel_stt_download", "test_stt_models")}
    engine.stt_models_overview = lambda: ov
    engine.use_stt_model = lambda r: calls.append(("use", r)) or {"ok": True}
    engine.delete_stt_model = lambda r: calls.append(("del", r)) or {"ok": True, "freed": 74_000_000}
    engine.cancel_stt_download = lambda r: calls.append(("cancel", r)) or {"ok": True}
    engine.search_stt_models = lambda q: calls.append(("search", q)) or {"ok": True, "results": [
        {**stt_models.describe("mlx-community/whisper-base-mlx"), "size": 145_000_000, "installed": False}]}
    engine.test_stt_models = lambda: calls.append(("test",)) or {"ok": True}
    try:
        js('openSettings("models")')
        time.sleep(1.0)
        out["models_tab"] = js('!document.getElementById("models-panel").classList.contains("off-tab")')
        out["models_active"] = js(f'!!document.querySelector(\'.mdl-card.active[data-repo="{P}"]\') && document.getElementById("mdl-disk").textContent === "2.5 GB used"')
        out["models_sizes"] = js(f'document.querySelector(\'#models-panel .mdl-card[data-repo="{W}"]\').textContent.includes("74 MB")')
        out["models_recommended"] = js('document.querySelectorAll("#models-panel [data-mdl-get]").length === 2 && document.querySelector(".mdl-prog i").style.width === "25%"')
        out["models_chips"] = js('document.getElementById("models-panel").textContent.includes("Custom words: Prompt + correction")')
        out["models_delete_only_other"] = js(f'document.querySelectorAll("[data-mdl-del]").length === 1 && document.querySelector("[data-mdl-del]").dataset.mdlDel === "{W}"')
        js(f'document.querySelector(\'[data-mdl-use="{W}"]\').click()')
        time.sleep(0.6)
        js('document.querySelector("[data-mdl-cancel]").click()')
        time.sleep(0.6)
        js('document.getElementById("mdl-q").value = "whisper base"; document.getElementById("mdl-go").click()')
        time.sleep(1.0)
        out["models_search"] = js('!!document.querySelector(\'#mdl-results [data-mdl-get="mlx-community/whisper-base-mlx"]\')')
        ov["test"] = {"running": False, "status": "Done.", "result": {"source": "recordings", "audio_s": 12.3, "has_refs": True,
                      "samples": [{"name": "a.flac", "ref": "hello world"}],
                      "models": [{"repo": P, "name": "Parakeet TDT 0.6B v2", "speed": 40.1, "agreement": 98.0, "load_s": 1.2, "outputs": ["hello world"]},
                                 {"repo": W, "name": "whisper-tiny.en-mlx", "speed": 70.0, "agreement": 90.0, "load_s": 0.3, "outputs": ["hello word"]}]}}
        js('document.getElementById("mdl-test").click()')
        time.sleep(1.0)
        js('document.getElementById("mdl-outs").click()')
        time.sleep(0.3)
        out["models_test"] = js('document.getElementById("models-panel").textContent.includes("98%") && document.getElementById("models-panel").textContent.includes("hello word")')
        out["models_calls"] = calls[:4] == [("use", W), ("cancel", "mlx-community/whisper-large-v3-turbo"), ("search", "whisper base"), ("test",)]
        if out["models_calls"] is not True:
            out["models_calls"] = str(calls)
        js('showSettingsTab("general"); document.getElementById("settings").close()')
        # 10.6 notch toggle: enabled only with a notch (this Mac's answer, whatever it is)
        import notch
        has = notch.has_notch_safe()
        js('openSettings("general")')
        time.sleep(0.8)
        out["notch_toggle"] = js('document.getElementById("set-notch").disabled') == (not has) and \
            ("Needs a Mac with a notch" in js('document.getElementById("set-notch-note").textContent')) == (not has)
        js('showSettingsTab("general"); document.getElementById("settings").close()')
        # 10.7 Feedback tab (the opener is stubbed: nothing opens)
        opened = []
        if api is not None:
            api._feedback_opener = opened.append
        js('openSettings("feedback")')
        time.sleep(0.8)
        out["fb_tab"] = js('!document.getElementById("fb-panel").classList.contains("off-tab") && document.getElementById("fb-email").hidden && !document.getElementById("fb-github").hidden')
        js('document.querySelector(\'[data-fb-kind="Idea"]\').click()')
        js('document.getElementById("fb-diag-show").click()')
        time.sleep(1.0)
        out["fb_review"] = js('!document.getElementById("fb-preview").hidden && document.getElementById("fb-preview").textContent.includes("- CVA ")')
        js('document.getElementById("fb-text").value = "Please add a dark mode for the notch"; document.getElementById("fb-diag").checked = true; document.getElementById("fb-github").click()')
        time.sleep(1.0)
        out["fb_send"] = len(opened) == 1 and opened[0].startswith("https://github.com/") and "%5BIdea%5D" in opened[0] \
            and "Opened GitHub" in js('document.getElementById("fb-msg").textContent')
        js('showSettingsTab("general"); document.getElementById("settings").close()')
        # 10.4 Custom Words: Add -> chip, ✕ -> gone (the real engine, temp data dir)
        js('openSettings("audio")')
        time.sleep(0.8)
        chips = lambda: js('[...document.querySelectorAll("#cw-chips .cw-chip")].map(c => c.firstChild.textContent).join(",")')
        out["words_defaults"] = chips() == ",".join(engine.custom_words())
        js('document.getElementById("cw-input").value = "Kubernetes"; document.getElementById("cw-add").click()')
        time.sleep(0.6)
        out["words_add"] = chips().endswith(",Kubernetes") and "Kubernetes" in engine.custom_words() and js('document.getElementById("cw-input").value === ""')
        js('document.getElementById("cw-input").value = "kubernetes"; document.getElementById("cw-add").click()')
        time.sleep(0.6)
        out["words_dup"] = "already" in js('document.getElementById("cw-msg").textContent')
        js('[...document.querySelectorAll("#cw-chips .cw-chip")].find(c => c.firstChild.textContent === "Kubernetes").querySelector(".cw-x").click()')
        time.sleep(0.6)
        out["words_remove"] = "Kubernetes" not in chips() and "Kubernetes" not in engine.custom_words()
        js('showSettingsTab("general"); document.getElementById("settings").close()')
    except Exception as e:
        out["round10_error"] = repr(e)
    finally:
        for k, v in saved.items():
            setattr(engine, k, v)
    return out


def round9_checks(win, engine):
    """9.3 About tab (9.4 and 9.5 add their checks here too)."""
    out = {}
    try:
        win.evaluate_js('openSettings("about")')
        time.sleep(1.0)
        out["about_tab"] = win.evaluate_js('document.querySelector("#stabs [data-stab=about]").classList.contains("on") && !document.getElementById("about-panel").classList.contains("off-tab")')
        out["about_me"] = win.evaluate_js('document.getElementById("about-me").textContent.startsWith("I\'m Daksh Garg, an indie developer") && document.getElementById("about-me").textContent.endsWith("developer experience.")')
        out["about_version"] = win.evaluate_js('/^Version \\S+ \\(build \\S+\\) · MIT license/.test(document.getElementById("about-ver").textContent)')
        out["about_links"] = win.evaluate_js('document.querySelectorAll("[data-about-link]").length === 2 && document.querySelector("[data-about-link=website]").textContent === "dakshgarg.dev"')
        out["about_why_history"] = win.evaluate_js('document.getElementById("about-why").textContent.startsWith("To get developers back into flow") && !document.getElementById("about-history") && document.getElementById("about-icon").naturalWidth > 0')
        out["about_setup_btn"] = win.evaluate_js('!!document.getElementById("about-setup")')
        win.evaluate_js('showSettingsTab("general"); document.getElementById("settings").close()')
        # 9.5 images: a 3000x1000 canvas image is downscaled to 2000 px, shown, removable, then sent
        sent = []
        orig_send = engine.send_text
        engine.send_text = lambda text, via="text", audio=None, images=None: sent.append((text, images))
        win.evaluate_js("""(async () => { const c = document.createElement('canvas'); c.width = 3000; c.height = 1000;
          const g = c.getContext('2d'); g.fillStyle = '#c33'; g.fillRect(0, 0, 3000, 1000);
          const b = await new Promise((r) => c.toBlob(r, 'image/png'));
          window.__r9img = new File([b], 'wide.png', {type: 'image/png'}); await addImages([window.__r9img]); window.__r9done = 1; })()""")
        time.sleep(1.5)
        out["img_downscaled"] = win.evaluate_js('window.__r9done === 1 && PENDING.length === 1 && PENDING[0].w === 2000 && PENDING[0].h === 667')
        out["img_thumb"] = win.evaluate_js('!document.getElementById("attach-strip").hidden && document.querySelectorAll("#attach-strip .att").length === 1 && !document.getElementById("send-btn").disabled')
        win.evaluate_js('document.querySelector("#attach-strip [data-rm]").click()')
        out["img_removed"] = win.evaluate_js('PENDING.length === 0 && document.getElementById("attach-strip").hidden')
        win.evaluate_js('addImages([window.__r9img]).then(() => { document.getElementById("input").value = "what is this?"; send(); window.__r9sent = 1; })')
        time.sleep(1.5)
        out["img_sent"] = bool(sent) and sent[-1][0] == "what is this?" and len(sent[-1][1] or []) == 1 \
            and str(sent[-1][1][0]["data"]).startswith("data:image/png;base64,") and sent[-1][1][0]["w"] == 2000
        out["img_composer_cleared"] = win.evaluate_js('PENDING.length === 0 && document.getElementById("attach-strip").hidden')
        engine.send_text = orig_send
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
        stored = engine.store_images(engine.chat["id"], [{"data": png, "media_type": "image/png", "w": 1, "h": 1}])
        msg = {"role": "user", "text": "look", "via": "text", "images": stored, "t": 0}
        win.evaluate_js(f"window.__engine({{type: 'message', chat_id: S.chat.id, message: {json.dumps(msg)}, index: 9999}})")
        time.sleep(1.0)
        out["img_in_message"] = win.evaluate_js('(() => { const i = document.querySelector(".msg-imgs img"); return !!i && i.src.startsWith("data:image/png"); })()')
        win.evaluate_js('document.querySelector(".msg-imgs img").click()')
        time.sleep(0.3)
        out["img_lightbox"] = win.evaluate_js('document.getElementById("img-view").open && document.querySelector("#img-view img").src.startsWith("data:image/png")')
        win.evaluate_js('document.getElementById("img-view").close()')
    except Exception as e:
        out["js_error"] = str(e)[:300]
    return out


def round8_checks(win, engine):
    """8.1 Context tab and 8.3 Archive / Archived filter in the real UI."""
    import orchestrator
    out = {}
    try:
        win.evaluate_js('openSettings("context")')
        time.sleep(1.0)
        out["ctx_default_shown"] = win.evaluate_js('document.getElementById("ctx-main").value.startsWith("# CVA") && !document.getElementById("ctx-helper") && /About \\d+ tokens · default/.test(document.getElementById("ctx-main-n").textContent)')
        win.evaluate_js('document.getElementById("ctx-main").value = "Short custom text."; document.getElementById("ctx-main").dispatchEvent(new Event("input")); document.querySelector("[data-ctx-save=main]").click()')
        time.sleep(1.0)
        out["ctx_saved"] = engine.settings.get("context_prompt") == "Short custom text."
        win.evaluate_js('document.querySelector("[data-ctx-reset=main]").click()')
        time.sleep(1.0)
        out["ctx_reset"] = engine.settings.get("context_prompt") == "" and win.evaluate_js('document.getElementById("ctx-main").value.startsWith("# CVA")')
        win.evaluate_js('showSettingsTab("general"); document.getElementById("settings").close()')
        hub = engine.hub
        done = orchestrator.Agent("q1", "finished-one", "root", 1, "t", "w")
        done.status = "done"
        hub.agents[done.id] = done
        win.evaluate_js(f"window.__engine({json.dumps({'type': 'agents', 'tree': hub.tree()})})")
        win.evaluate_js('openPanel("agents")')
        time.sleep(0.5)
        out["archive_buttons"] = win.evaluate_js('!!document.querySelector("#agents-panel li[data-id=q1] [data-arch=\'1\']") && !!document.querySelector("#agents-panel [data-archall]")')
        win.evaluate_js('document.querySelector("#agents-panel li[data-id=q1] [data-arch=\'1\']").click()')
        time.sleep(1.0)
        push = lambda: win.evaluate_js(f"window.__engine({json.dumps({'type': 'agents', 'tree': hub.tree()})})")
        push()                 # (this test engine's emit doesn't reach the window: push the tree like the app does)
        time.sleep(0.3)
        out["archived"] = bool(done.archived_at) and win.evaluate_js('!document.querySelector("#agents-panel li[data-id=q1]") && document.querySelector("#agents-panel [data-filter=archived]").textContent.includes("(1)")')
        win.evaluate_js('document.querySelector("#agents-panel [data-filter=archived]").click()')
        time.sleep(0.3)
        out["archived_list"] = win.evaluate_js('!!document.querySelector("#agents-panel li[data-id=q1] [data-arch=\'0\']") && !!document.querySelector("#agents-panel li[data-id=q1] [data-del]")')
        win.evaluate_js('document.querySelector("#agents-panel li[data-id=q1] [data-arch=\'0\']").click()')
        time.sleep(1.0)
        push()
        time.sleep(0.3)
        out["unarchived"] = done.archived_at is None and win.evaluate_js('!!document.querySelector("#agents-panel li[data-id=q1]")')
        hub.agents.pop("q1", None)
        win.evaluate_js(f"window.__engine({json.dumps({'type': 'agents', 'tree': hub.tree()})})")
    except Exception as e:
        out["js_error"] = str(e)[:300]
    return out


def round5_checks(win, engine):
    try:                       # a JS error must fail the test, not hang it
        out = json.loads(win.evaluate_js(R5_CHATS_JS))
        out.update(json.loads(win.evaluate_js(R5_SETTINGS_JS)))
        win.evaluate_js(R5_TOOLS_JS)
        time.sleep(1.0)
        out.update(json.loads(win.evaluate_js(R5_TOOLS_JS2)))
        # turning a tool off from the Tools tab reaches the engine (and the session's tool list)
        win.evaluate_js('(() => { const c = document.querySelector(\'#tools-panel [data-ton="WebFetch"]\'); c.checked = false; c.dispatchEvent(new Event("change")); })()')
        time.sleep(1.0)
        out["tool_off_saved"] = "WebFetch" in (engine.settings.get("disabled_tools") or [])
        engine.set_tool_enabled("WebFetch", True)
        win.evaluate_js('document.getElementById("settings").close()')
        return out
    except Exception as e:
        return {"js_error": str(e)[:300]}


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
        wsc = mode_checks(win, engine)       # R8 (auto_listen is off here, so the mic never opens)
        wsc.update(workspace_change_checks(win, engine))
        print("MODE + WORKSPACE CHANGE:", json.dumps(wsc), flush=True)
        lib = library_checks(win)
        print("LIBRARY:", json.dumps(lib), flush=True)
        r4, r4raw = round4_checks(win, engine)
        print("ROUND 4:", json.dumps(r4raw), flush=True)
        r5 = round5_checks(win, engine)
        print("ROUND 5:", json.dumps(r5), flush=True)
        result.setdefault("r5", r5)
        r6 = round6_checks(win, engine)
        print("ROUND 6:", json.dumps(r6), flush=True)
        import scroll_checks   # 7.1
        r7 = scroll_checks.main_chat_checks(win)
        r7.update(scroll_checks.agent_view_checks(win, engine))
        r7.update(update_ui_checks(win, engine))
        print("ROUND 7:", json.dumps(r7), flush=True)
        r8 = round8_checks(win, engine)
        print("ROUND 8:", json.dumps(r8), flush=True)
        r9 = round9_checks(win, engine)
        print("ROUND 9:", json.dumps(r9), flush=True)
        r10 = round10_checks(win, engine, api)
        print("ROUND 10:", json.dumps(r10), flush=True)
        result["fail"] = [k for k, v in lib.items() if v is not True]
        result["fail"] += [f"round4.{k}" for k, v in r4.items() if v is not True]
        result["fail"] += [f"round5.{k}" for k, v in r5.items() if v is not True]
        result["fail"] += [f"round6.{k}" for k, v in r6.items() if v is not True]
        result["fail"] += [f"round7.{k}" for k, v in r7.items() if v is not True]
        result["fail"] += [f"round8.{k}" for k, v in r8.items() if v is not True]
        result["fail"] += [f"round9.{k}" for k, v in r9.items() if v is not True]
        result["fail"] += [f"round10.{k}" for k, v in r10.items() if v is not True]
        result["fail"] += [f"ws_change.{k}" for k, v in wsc.items() if v is not True]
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
        # R6: Settings > "Run setup again" opens the wizard (closable, since setup was done before)
        win.evaluate_js('openSettings(); document.getElementById("set-wizard-btn").click()')
        time.sleep(1)
        again = win.evaluate_js('JSON.stringify({open: Wizard.isOpen(), step: Wizard.step(), close: !!document.querySelector("#wizard [data-act=close]"), settings_closed: !document.getElementById("settings").open})')
        win.evaluate_js('document.querySelector("#wizard [data-act=close]").click()')
        time.sleep(0.3)
        closed = win.evaluate_js("!Wizard.isOpen()")
        print("RUN SETUP AGAIN:", again, "closed:", closed, flush=True)
        if json.loads(again) != {"open": True, "step": 1, "close": True, "settings_closed": True} or not closed:
            result["fail"].append("run_setup_again")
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


def mode_checks(win, engine):
    """R8: the voice/typing toggle renders, switching saves the mode, typing hides the mic button."""
    js = win.evaluate_js
    out = {"mode_toggle": js('[...document.querySelectorAll("#mode-toggle button")].map(b => b.dataset.mode + (b.classList.contains("on") ? "*" : "")).join(",")') == "voice*,typing"}
    js('document.querySelector("#mode-toggle [data-mode=typing]").click()')
    time.sleep(1)
    saved = json.loads((data / "settings.json").read_text()).get("mode")
    out["typing_saved"] = saved == "typing" and engine.settings["mode"] == "typing"
    out["typing_ui"] = js('document.querySelector("#mode-toggle [data-mode=typing]").classList.contains("on") && getComputedStyle(document.getElementById("mic-btn")).display === "none" && document.getElementById("input").placeholder === "Type a message…"')
    out["typing_mic_off"] = not engine.listening
    js('document.querySelector("#mode-toggle [data-mode=voice]").click()')
    time.sleep(1)
    out["voice_back"] = engine.settings["mode"] == "voice" and js('getComputedStyle(document.getElementById("mic-btn")).display !== "none"')
    return out


def workspace_change_checks(win, engine):
    """R7: the change-folder dialog offers copy / move / fresh / cancel with the restart warning, and
    picking Copy carries the setup and switches the orchestrator to the new folder."""
    js = win.evaluate_js
    out = {}
    new = data / "workspace-2"
    js(f"changeWorkspaceTo({json.dumps(str(new))})")
    time.sleep(1)
    out["dialog_open"] = js('document.getElementById("ws-change").open')
    out["four_choices"] = js('[...document.querySelectorAll("#wsc-btns button")].map(b => b.dataset.mode).join(",")') == "copy,move,fresh,cancel"
    out["restart_warning"] = "restarts in the new folder" in js('document.querySelector("#ws-change .wsc-warn").textContent')
    js('document.querySelector("#wsc-btns [data-mode=cancel]").click()')
    time.sleep(0.5)
    out["cancel_keeps_folder"] = engine.settings["cwd"] == str(ws) and not new.exists()
    js(f"changeWorkspaceTo({json.dumps(str(new))})")
    time.sleep(1)
    js('document.querySelector("#wsc-btns [data-mode=copy]").click()')
    time.sleep(1.5)
    out["copied"] = (new / "CLAUDE.md").is_file() and (new / ".claude/agents/coder.md").is_file() and (ws / "CLAUDE.md").is_file()
    out["switched"] = engine.settings["cwd"] == str(new) and js("S.settings.cwd") == str(new)
    engine.update_settings({"cwd": str(ws)})        # back, for the checks that follow
    time.sleep(1)
    return out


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
    out["agents"] = names() == "__helper__,coder,researcher,reviewer"
    out["agent_tools"] = "tools: Read, Edit, Write, Bash, Grep, Glob" in js('document.querySelector(\'#library-panel .lib-item[data-id="coder"]\').textContent')
    # 10.2: the helper prompt is a pinned entry; built-in types are marked
    out["builtin_badges"] = js('[...document.querySelectorAll("#library-panel .lib-badge")].map(e => e.textContent).join(",")') == "default,built in,built in,built in"
    js('document.querySelector(\'.lib-item[data-id="__helper__"] .lib-head\').click()')
    time.sleep(0.7)
    out["helper_editor"] = "helper agent" in (js('(document.getElementById("lib-editor") || {}).value || ""') or "")
    js('const e = document.getElementById("lib-editor"); e.value = "Short helper text."; e.dispatchEvent(new Event("input")); document.querySelector(\'[data-act="hsave"]\').click()')
    time.sleep(1)
    out["helper_saved"] = js('document.querySelector(\'.lib-item[data-id="__helper__"] .lib-badge\').textContent') == "edited"
    js('document.querySelector(\'[data-act="hreset"]\').click()')
    time.sleep(1)
    out["helper_reset"] = js('document.querySelector(\'.lib-item[data-id="__helper__"] .lib-badge\').textContent') == "default"
    js('document.querySelector(\'.lib-item[data-id="__helper__"] .lib-head\').click()')
    time.sleep(0.3)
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


# ---------------------------------------------------------------- R6: setup wizard run

def wizard_main():
    """9.4: the six-step setup (Welcome, Claude sign-in, Permissions, Models, Test, Finish)."""
    from setup_wizard import MIC_PANE, MODELS, PANES, TEST_VOICE, SetupWizard

    api = appmain.Api()
    engine = appmain.Engine(lambda ev: None)
    engine.emit = lambda ev: None
    api._engine = engine
    ws = Path(tempfile.mkdtemp(prefix="voice-agent-ui-test-ws-")) / "Orchestrator"
    stt, tts = MODELS[0]["repo"], MODELS[1]["repo"]
    cached, downloads, opened, spoken, mic, listen_calls, reloads = {stt}, [], [], [], [], [], []
    claude = {"logged_in": False, "error": None}
    perms = {"mic": "not_determined", "accessibility": False, "screen": None}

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
                              mic_status=lambda: perms["mic"], opener=opened.append,
                              open_mic=lambda: mic.append("open") or True, close_mic=lambda: mic.append("close"),
                              speak=spoken.append, claude_status=lambda: dict(claude),
                              perm_status=lambda: dict(perms))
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

    def next_label():
        return js("document.getElementById('wz-next').textContent")

    def run():
        try:
            engine.start()
            check("opens_on_first_run", step_is(1))
            check("progress_dots", js("document.querySelectorAll('#wizard .wz-progress i').length") == 6)
            check("no_close_on_first_run", js("!document.querySelector('#wizard [data-act=close]')"))
            check("skip_setup_shown", js("!!document.getElementById('wz-skip-all')"))
            click("#wz-next")
            # 2 Claude sign-in: not signed in -> Sign in opens Terminal -> signs in -> updates by itself
            check("step2_claude", step_is(2))
            check("claude_status", wait_for("document.getElementById('wz-claude-dot').dataset.status === 'no'"))
            check("claude_skip_label", next_label() == "Skip for now")
            click("#wz-claude-login")
            check("claude_login_terminal", _wait(lambda: len(opened) == 1) and opened[0][:3] == ["open", "-a", "Terminal"]
                  and opened[0][3].endswith("claude-sign-in.command"), opened)
            check("claude_waiting_msg", wait_for("document.getElementById('wz-claude-msg').textContent.includes('Waiting')", 3))
            claude.update(logged_in=True, plan="max")
            check("claude_live_recheck", wait_for("document.getElementById('wz-claude-dot').dataset.status === 'yes'", 8)
                  and next_label() == "Next")
            click("#wz-next")
            # 3 Permissions: three rows, Grant opens the right pane, re-checked live
            check("step3_perms", step_is(3))
            check("perm_rows", wait_for("document.querySelectorAll('#wz-perms [data-perm]').length === 3"))
            check("perm_status", js("document.querySelector('[data-perm=mic]').dataset.status") == "wait"
                  and js("document.querySelector('[data-perm=accessibility]').dataset.status") == "bad")
            click("[data-perm=mic] [data-act=grant]")
            click("[data-perm=accessibility] [data-act=grant]")
            click("[data-perm=screen] [data-act=grant]")
            check("grant_panes", _wait(lambda: len(opened) == 4) and opened[1:] == [["open", MIC_PANE], ["open", PANES["accessibility"]],
                                                                                 ["open", PANES["screen"]]], opened)
            perms.update(mic="authorized", accessibility=True)
            check("perm_live_recheck", wait_for("document.querySelector('[data-perm=mic]').dataset.status === 'ok' && "
                                                "document.querySelector('[data-perm=accessibility]').dataset.status === 'ok' && "
                                                "!document.querySelector('[data-perm=accessibility] [data-act=grant]')", 6))
            click("#wz-next")
            # 4 Models: Parakeet cached, Kokoro missing (download with progress), VAD included
            check("step4_models", step_is(4))
            check("stt_cached", wait_for("document.querySelector('[data-model=stt]').dataset.status === 'done'"))
            check("tts_missing", js("document.querySelector('[data-model=tts]').dataset.status") == "missing")
            check("vad_included", js("document.querySelector('[data-model=vad]').textContent.includes('Included')"))
            check("sizes_shown", js("document.querySelector('[data-model=stt] small').textContent.includes('GB')"))
            check("skip_label", next_label() == "Skip for now")
            click("[data-act=dl][data-id=tts]")
            check("downloading", wait_for("document.querySelector('[data-model=tts]').dataset.status === 'downloading'", 3))
            check("downloaded", wait_for("document.querySelector('[data-model=tts]').dataset.status === 'done'"))
            check("next_label", wait_for("document.getElementById('wz-next').textContent === 'Next'", 3))
            check("download_stubbed", downloads == [tts] and reloads == [True], f"{downloads} {reloads}")
            click("#wz-next")
            # 5 Test: level meter + live transcript from the engine's events, final transcript, test voice
            check("step5_test", step_is(5))
            click("#wz-voice-btn")
            check("voice_listening", wait_for("true") and _wait(lambda: api._wizard.voice.state == "listening"))
            check("hook_set", engine.utterance_hook is not None and mic == ["open"], mic)
            wait_for("document.getElementById('wz-voice-btn').textContent === 'Stop'", 3)
            js('window.__engine({type: "level", value: 0.5}); window.__engine({type: "partial", gen: 1, text: "testing one"})')
            check("level_meter", wait_for("document.querySelector('#wz-meter span').style.width === '50%'", 3))
            check("live_partial", wait_for("document.getElementById('wz-transcript').textContent === 'testing one'", 3))
            engine.utterance_hook("testing one two three")      # what the engine does with a transcript
            check("transcript_shown", wait_for("document.getElementById('wz-transcript').textContent.includes('testing one two three')"))
            check("reply_spoken", len(spoken) == 1 and "testing one two three" in spoken[0], spoken)
            check("not_sent_to_claude", not engine.chat["messages"])
            click("#wz-play-btn")
            check("test_voice", _wait(lambda: len(spoken) == 2) and spoken[1] == TEST_VOICE
                  and wait_for("document.getElementById('wz-voice-msg').textContent.startsWith('Playing')", 3), spoken)
            click("#wz-hp-yes")
            click("#wz-next")
            # 6 Finish: mode + workspace folder, More options
            check("step6_finish", step_is(6))
            check("done_label", next_label() == "Done")
            default = js("document.getElementById('wz-path').value")
            check("default_path", str(default).endswith("Desktop/Orchestrator"), default)
            vals = json.loads(js("JSON.stringify(Object.fromEntries([...document.querySelectorAll('#wizard input[data-key]')].map(i => [i.dataset.key, i.checked])))"))
            check("defaults", vals == {"mute": True, "auto_listen": True, "barge_in": True, "full_access": False,
                                       "auto_approve_helpers": False,
                                       "record_voice": False, "smart_turn": False}, vals)   # mute row = "Speak replies"
            click("#wizard input[data-key=mute]")           # keep the test silent and the mic closed
            click("#wizard input[data-key=auto_listen]")
            click("#wz-mode-typing")
            js(f"const i = document.getElementById('wz-path'); i.value = {json.dumps(str(ws))};"
               "i.dispatchEvent(new Event('change', {bubbles: true}))")
            click("#wz-next")
            check("closed", wait_for("!Wizard.isOpen()"))
            check("workspace_made", (ws / "CLAUDE.md").is_file() and (ws / ".claude" / "agents").is_dir()
                  and (ws / ".claude" / "skills").is_dir())
            saved = json.loads((data / "settings.json").read_text())
            want = {"setup_completed": True, "cwd": str(ws), "barge_in": True, "auto_listen": False, "mute": True,
                    "record_voice": False, "smart_turn": False, "full_access": False, "mode": "typing"}
            check("saved_settings", all(saved.get(k) == v for k, v in want.items()),
                  {k: saved.get(k) for k in want})
            check("ui_settings", js("S.settings.setup_completed === true"))
            # run again (from Settings > About): Skip setup closes it and keeps the folder untouched
            (ws / "CLAUDE.md").write_text("edited by the user")
            js("Wizard.open(true)")
            check("rerun_open", step_is(1) and js("!!document.querySelector('#wizard [data-act=close]')"))
            click("#wz-skip-all")
            check("skip_closes", wait_for("!Wizard.isOpen()"))
            check("not_overwritten", (ws / "CLAUDE.md").read_text() == "edited by the user")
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
