"""4.8: the phone-first layout, in a HIDDEN pywebview window at phone size (390x844) and at desktop size.
Real Api/Engine, temp data dir, muted, mic off, no audio.

  .venv/bin/python tests/phone_ui_test.py

Phone checks, in every state (empty, long messages, chats sheet, agents/usage/schedules sheet, settings
sheet, a popup, the agent view, the full tree): no horizontal scrolling, every visible control is inside
the screen and at least 44x44 px, nothing is hover-only, no JS errors. Desktop: no phone class, the
sidebars are where they were, no JS errors. Prints PASS/FAIL lines, exits non-zero on failure.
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
data = Path(tempfile.mkdtemp(prefix="cva-phone-ui-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(data)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
ws = data / "workspace"
shutil.copytree(ROOT / "workspace-template", ws)
(data / "settings.json").write_text(json.dumps({"cwd": str(ws), "mute": True, "auto_listen": False,
                                                "model": "claude-haiku-5-5", "setup_completed": True}))
sys.argv = [sys.argv[0]]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))
import main as appmain  # noqa: E402
import webview  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:400]) if detail else ''}", flush=True)


SETUP = r"""
(() => {
  window.__errs = window.__errs || [];
  if (!document.getElementById("no-anim")) {   // hidden windows don't run CSS transitions: test the end state
    const st = document.createElement("style"); st.id = "no-anim"; st.textContent = "*, *::before, *::after { transition: none !important; animation: none !important; }";
    document.head.appendChild(st); }
  if (!window.__errHook) { window.__errHook = true;
    window.addEventListener("error", (e) => window.__errs.push(String(e.message)));
    window.addEventListener("unhandledrejection", (e) => window.__errs.push("rejection: " + String(e.reason))); }
  return true;
})()
"""

AUDIT = r"""
((layer) => {
  const W = window.innerWidth, H = window.innerHeight;
  const root = layer ? document.querySelector(layer) : document;
  const vis = (el) => { const st = getComputedStyle(el); if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect(); if (r.width === 0 || r.height === 0) return false;
    for (let p = el.parentElement; p; p = p.parentElement) { const ps = getComputedStyle(p); if (ps.display === "none" || ps.visibility === "hidden") return false; }
    return true; };
  const sel = "button, a[href], a[data-child], input:not([type=checkbox]):not([type=hidden]), select, textarea, label.switch, .chat-item, .ag-card:not(.root), [data-open]";
  const small = [], outside = [];
  root.querySelectorAll(sel).forEach((el) => {
    if (!vis(el)) return;
    if (el.closest(".switch") && el.tagName === "INPUT") return;
    const r = el.getBoundingClientRect();
    // a control the user can't see because its sheet is slid off screen doesn't count
    if (r.right <= 0 || r.left >= W) return;
    const name = (el.id ? "#" + el.id : el.tagName.toLowerCase() + "." + String(el.className).split(" ")[0]) + " '" + (el.textContent || el.placeholder || "").trim().slice(0, 18) + "'";
    if (r.width < 43.5 || r.height < 43.5) small.push(`${name} ${Math.round(r.width)}x${Math.round(r.height)}`);
    if (r.left < -1 || r.right > W + 1) outside.push(`${name} ${Math.round(r.left)}..${Math.round(r.right)}`);
  });
  const hscroll = document.documentElement.scrollWidth > W + 1 || document.body.scrollWidth > W + 1;
  const wide = [...document.querySelectorAll("#scroll, .rpanel.on, .dlg-body, .av-body, .ft-body")].filter((e) => vis(e) && e.scrollWidth > e.clientWidth + 1).map((e) => e.className || e.id);
  return JSON.stringify({small, outside, hscroll, wide, errs: window.__errs, W, H});
})
"""


def audit(win, label, layer=None, allow_small=()):
    r = json.loads(win.evaluate_js(f"({AUDIT})({json.dumps(layer)})"))
    small = [x for x in r["small"] if not any(a in x for a in allow_small)]
    check(f"4.8 phone [{label}] no horizontal scrolling", not r["hscroll"] and not r["wide"], r["wide"])
    check(f"4.8 phone [{label}] every control inside the screen", not r["outside"], r["outside"])
    check(f"4.8 phone [{label}] touch-sized controls (>=44px)", not small, small)
    return r


def ev(win, event):
    win.evaluate_js(f"window.__engine({json.dumps(event)})")


def phone_run(win, engine):
    time.sleep(5)
    win.evaluate_js(SETUP)
    st = json.loads(win.evaluate_js('JSON.stringify({phone: document.documentElement.classList.contains("phone"), W: innerWidth, '
                                    'rightVisible: document.getElementById("rightbar").getBoundingClientRect().left < innerWidth - 1, '
                                    'sideVisible: document.querySelector(".sidebar").getBoundingClientRect().right > 1})'))
    check("4.8 phone viewport gets the phone layout", st["phone"] and st["W"] <= 400, st)
    check("4.8 phone: no right sidebar, no left sidebar on screen", not st["rightVisible"] and not st["sideVisible"], st)
    keys = json.loads(win.evaluate_js('''JSON.stringify((() => { const r = (id) => { const b = document.getElementById(id).getBoundingClientRect(); return [Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height)]; };
      return {mic: r("mic-btn"), send: r("send-btn"), input: r("input"), menu: r("toggle-sidebar"), agents: r("toggle-right"), H: innerHeight,
              inset: getComputedStyle(document.querySelector(".composer-wrap")).paddingBottom}; })())'''))
    check("4.8 phone: big round mic button in the bottom bar", keys["mic"][2] >= 56 and keys["mic"][1] > keys["H"] - 120, keys)
    check("4.8 phone: bottom input bar (input + send at the bottom)", keys["input"][1] > keys["H"] - 140 and keys["send"][1] > keys["H"] - 120)
    check("4.8 phone: top bar with menu and agents buttons", keys["menu"][1] < 80 and keys["agents"][1] < 80)
    audit(win, "empty")
    long = "A very long line without spaces: " + "x" * 300
    ev(win, {"type": "message", "chat_id": "?", "index": 0, "message": {}})
    win.evaluate_js(f'''(() => {{ const id = S.chat.id;
      window.__engine({{type: "message", chat_id: id, index: 0, message: {{role: "user", text: {json.dumps(long)}, via: "voice"}}}});
      window.__engine({{type: "message", chat_id: id, index: 1, message: {{role: "assistant", kind: "speech", text: "Here is the code."}}}});
      window.__engine({{type: "message", chat_id: id, index: 2, message: {{role: "assistant", kind: "text", text: "```\\n" + "const reallyLongVariableName = someFunction(argumentNumberOne, argumentNumberTwo, argumentNumberThree);\\n```"}}}});
      window.__engine({{type: "message", chat_id: id, index: 3, message: {{role: "assistant", kind: "tool", text: "Ran ls -la /some/very/long/path/that/keeps/going/and/going"}}}});
      window.__engine({{type: "message", chat_id: id, index: 4, message: {{role: "app", kind: "reminder", text: "Reminder: call Sam about the very long contract renewal discussion"}}}});
      window.__engine({{type: "turn_done", took: 1}});
      return true; }})()''')
    time.sleep(0.4)
    audit(win, "messages")
    ev(win, {"type": "prompt", "prompt": {"id": "q1", "kind": "question", "questions": [
        {"question": "Which colour?", "options": [{"label": "Red", "description": "warm"}, {"label": "Blue"}]}]}})
    ev(win, {"type": "prompt", "prompt": {"id": "c1", "kind": "confirm", "title": "coder was interrupted",
                                          "detail": "Continue from where it left off?", "yes": "Continue", "no": "Discard"}})
    time.sleep(0.3)
    audit(win, "popups")
    ev(win, {"type": "prompt_done", "id": "q1"})
    ev(win, {"type": "prompt_done", "id": "c1"})
    # chats sheet
    win.evaluate_js('document.getElementById("toggle-sidebar").click()')
    time.sleep(0.5)
    st = json.loads(win.evaluate_js('JSON.stringify({open: document.getElementById("app").classList.contains("chats-open"), '
                                    'left: Math.round(document.querySelector(".sidebar").getBoundingClientRect().left), '
                                    'del: getComputedStyle(document.querySelector(".chat-item .del") || document.body).opacity})'))
    check("4.8 phone: chats open as a full-screen sheet", st["open"] and st["left"] == 0, st)
    check("4.8 phone: no hover-only controls (delete is visible)", st["del"] in ("1", ""), st)
    audit(win, "chats sheet", ".sidebar")
    win.evaluate_js('document.querySelector(".sidebar .sheet-close").click()')
    time.sleep(0.4)
    # agents sheet with a tree
    ev(win, {"type": "agents", "tree": [
        {"id": "a1", "name": "researcher-with-a-long-name", "parent": "root", "depth": 1, "agent_type": "researcher", "status": "running",
         "activity": "Searching the web for something with a really long description that goes on", "task": "t", "messages": [], "created": 1,
         "internal": [{"id": "a1#t1", "sub": "t1", "parent": "a1", "internal": True, "name": "count files", "status": "running", "activity": "Glob", "created": 2}]},
        {"id": "a2", "name": "kid", "parent": "a1", "depth": 2, "status": "paused", "activity": "paused: limit", "task": "t", "messages": [], "created": 3, "internal": []}]})
    win.evaluate_js('document.getElementById("toggle-right").click()')
    time.sleep(0.5)
    st = json.loads(win.evaluate_js('JSON.stringify({open: document.getElementById("app").classList.contains("right-open"), '
                                    'left: Math.round(document.getElementById("rightbar").getBoundingClientRect().left), '
                                    'tab: document.querySelector(".rtab.on").dataset.panel, W: innerWidth})'))
    check("4.8 phone: agents open as a full-screen sheet", st["open"] and st["left"] == 0 and st["tab"] == "agents", st)
    audit(win, "agents sheet", "#rightbar")
    for tab in ("usage", "schedules", "agents_skills", "remote"):
        win.evaluate_js(f'openPanel("{tab}")')
        time.sleep(0.6)
        audit(win, f"{tab} sheet", "#rightbar")
    win.evaluate_js('openPanel("agents")')
    time.sleep(0.3)
    # full tree, then an agent view from it
    win.evaluate_js('document.querySelector("#agents-panel [data-full]").click()')
    time.sleep(0.4)
    audit(win, "full tree", "#full-tree")
    win.evaluate_js('document.querySelector("#full-tree [data-open=\\"a2\\"]").click()')
    time.sleep(0.6)
    audit(win, "agent view", "#agent-view")
    win.evaluate_js('window.closeAgentView(); window.closeFullTree(); document.querySelector("#rightbar .sheet-close").click()')
    time.sleep(0.4)
    win.evaluate_js('localStorage.removeItem("cva-settings-tab"); SET_TAB = "general"; document.getElementById("settings-btn").click()')
    time.sleep(0.5)
    vis = json.loads(win.evaluate_js('JSON.stringify([...document.querySelectorAll("#settings .dlg-body [data-tab]")].filter((f) => !f.classList.contains("off-tab") && f.offsetParent !== null).length)'))
    check("6.1 phone: settings opens with a tab's content shown", vis > 0, vis)
    st = json.loads(win.evaluate_js('JSON.stringify((() => { const r = document.getElementById("settings").getBoundingClientRect(); return {w: Math.round(r.width), h: Math.round(r.height), W: innerWidth, H: innerHeight}; })())'))
    check("4.8 phone: settings is a full-screen sheet", st["w"] >= st["W"] - 1 and st["h"] >= st["H"] - 1, st)
    audit(win, "settings sheet", "#settings")
    for tab in ("audio", "recording", "permissions", "advanced"):      # 6.2: styled controls on every tab
        win.evaluate_js(f'showSettingsTab("{tab}")')
        time.sleep(0.3)
        audit(win, f"settings {tab}", "#settings")
    win.evaluate_js('showSettingsTab("advanced"); document.querySelector("#set-unload + .cselect .cs-btn").click()')
    time.sleep(0.3)
    sh = json.loads(win.evaluate_js('JSON.stringify((() => { const l = document.querySelector("#set-unload + .cselect .cs-list"); const r = l.getBoundingClientRect(); return {open: !l.hidden, left: Math.round(r.left), w: Math.round(r.width), bottom: Math.round(r.bottom), W: innerWidth, H: innerHeight}; })())'))
    check("6.2 phone: a styled menu opens as a bottom sheet", sh["open"] and sh["left"] == 0 and sh["w"] >= sh["W"] - 1 and abs(sh["bottom"] - sh["H"]) <= 1, sh)
    audit(win, "settings menu open", "#settings")
    win.evaluate_js('closeCSelect(); showSettingsTab("general")')
    seg = json.loads(win.evaluate_js('JSON.stringify((() => { const r = document.querySelector("#set-mode + .seg").getBoundingClientRect(); return {w: Math.round(r.width), W: innerWidth}; })())'))
    check("6.2 phone: Mode toggle spans the sheet width", seg["w"] >= seg["W"] - 60, seg)
    win.evaluate_js('document.getElementById("settings").close()')
    import scroll_checks   # 7.1: the same auto-scroll rules in the phone layout
    for name, ok in scroll_checks.main_chat_checks(win, prefix="7.1 phone:").items():
        check(name, ok)
    win.evaluate_js('document.getElementById("scroll").scrollTop = 0')
    time.sleep(0.4)
    pill = json.loads(win.evaluate_js('JSON.stringify((() => { FOLLOW.added(1); const r = document.querySelector(".composer-wrap .follow-pill").getBoundingClientRect(); const o = {l: Math.round(r.left), r: Math.round(r.right), h: Math.round(r.height), W: innerWidth}; FOLLOW.toBottom(); return o; })())'))
    check("7.1 phone: the pill fits the screen and is easy to tap", pill["l"] >= 0 and pill["r"] <= pill["W"] and pill["h"] >= 40, pill)
    errs = json.loads(win.evaluate_js("JSON.stringify(window.__errs)"))
    check("4.8 phone: no JS errors", not errs, errs)


def desktop_run(win):
    time.sleep(5)
    win.evaluate_js(SETUP)
    win.evaluate_js('openPanel("agents")')
    time.sleep(0.4)
    st = json.loads(win.evaluate_js('''JSON.stringify({phone: document.documentElement.classList.contains("phone"),
      side: Math.round(document.querySelector(".sidebar").getBoundingClientRect().width),
      right: Math.round(document.getElementById("rightbar").getBoundingClientRect().width),
      rightLeft: Math.round(document.getElementById("rightbar").getBoundingClientRect().left), W: innerWidth,
      mic: Math.round(document.getElementById("mic-btn").getBoundingClientRect().width),
      hint: getComputedStyle(document.getElementById("hint")).display, errs: window.__errs})'''))
    check("4.8 desktop: no phone layout", not st["phone"], st)
    check("4.8 desktop: sidebars unchanged (264 px left, 320 px right panel)", st["side"] == 264 and st["right"] == 320
          and st["rightLeft"] == st["W"] - 320, st)
    check("4.8 desktop: composer unchanged (36 px mic, hint shown)", st["mic"] == 36 and st["hint"] != "none", st)
    check("4.8 desktop: no JS errors", not st["errs"], st["errs"])


def main():
    api = appmain.Api()
    engine = appmain.Engine(lambda e: None)
    engine.emit = lambda e: None
    api._engine = engine
    which = os.environ.get("CVA_PHONE_UI_SIZE", "phone")
    size = (390, 844) if which == "phone" else (1200, 800)
    win = webview.create_window("phone-ui-test", url=str(ROOT / "app" / "ui" / "index.html"), js_api=api,
                                hidden=True, width=size[0], height=size[1], min_size=(320, 480))
    api._window = win

    def run():
        engine.start()
        try:
            if which == "phone":
                phone_run(win, engine)
            else:
                desktop_run(win)
        except Exception as e:
            import traceback
            traceback.print_exc()
            check("crashed", False, e)
        engine.shutdown()
        win.destroy()

    webview.start(run)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed ({which})", flush=True)
    os._exit(1 if bad else 0)


if __name__ == "__main__":
    if len(sys.argv) == 1 and not os.environ.get("CVA_PHONE_UI_SIZE"):
        import subprocess
        codes = [subprocess.call([sys.executable, __file__], env={**os.environ, "CVA_PHONE_UI_SIZE": s})
                 for s in ("phone", "desktop")]
        sys.exit(1 if any(codes) else 0)
    main()
