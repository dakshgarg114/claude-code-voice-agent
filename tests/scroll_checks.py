"""7.1: chat auto-scroll checks, shared by ui_smoke_test.py (desktop + agent view) and phone_ui_test.py.

Each check feeds synthetic engine events into the real page (hidden webview) and compares the reading
position before and after: the first visible message (its data-k key) and its offset from the top of the
view. Scrolled up => that must not move, and the "New messages" pill must show; at the bottom => the view
follows.
"""
import json
import time

HELPERS = r"""
(() => {
  window.__r7pos = (sc, content, pillHost) => {
    const top = sc.getBoundingClientRect().top;
    const el = [...content.querySelectorAll("[data-k]")].find((e) => { const r = e.getBoundingClientRect(); return r.height > 0 && r.bottom > top + 1; });
    const pill = pillHost.querySelector(".follow-pill");
    return { top: Math.round(sc.scrollTop), k: el ? el.dataset.k : null, off: el ? Math.round(el.getBoundingClientRect().top - top) : null,
             dist: Math.round(sc.scrollHeight - sc.scrollTop - sc.clientHeight), pill: !!pill && pill.classList.contains("on"),
             pillText: pill ? pill.textContent : "", h: sc.scrollHeight, ch: sc.clientHeight };
  };
  window.__r7main = () => JSON.stringify(window.__r7pos(document.getElementById("scroll"), document.getElementById("messages"),
                                                       document.querySelector(".composer-wrap > .column")));
  window.__r7msg = (m) => { const idx = S.chat.messages.length; window.__engine({type: "message", chat_id: S.chat.id, index: idx, message: m}); return idx; };
  return true;
})()
"""


def _same(a, b):
    return a["k"] == b["k"] and abs(a["off"] - b["off"]) <= 1


def main_chat_checks(win, prefix="7.1"):
    """Main chat (desktop or phone layout). Returns {name: bool}."""
    js = win.evaluate_js
    out = {}
    pos = lambda: json.loads(js("window.__r7main()"))  # noqa: E731
    js(HELPERS)
    js('(() => { for (let i = 0; i < 40; i++) __r7msg(i % 2 ? {role: "assistant", kind: "speech", text: "Answer " + i + " " + "lorem ipsum dolor ".repeat(14)}'
       ' : {role: "user", text: "Question " + i + " " + "sit amet ".repeat(10), via: "text"});'
       ' window.__engine({type: "turn_done", chat_id: S.chat.id}); return true; })()')
    time.sleep(0.4)
    p = pos()
    out[f"{prefix} at bottom: a long chat follows new messages"] = p["dist"] <= 2 and p["h"] > 2 * p["ch"] and not p["pill"]
    js('document.getElementById("scroll").scrollTop = 600')
    time.sleep(0.4)
    before = pos()
    out[f"{prefix} scrolled up: not pinned"] = js("FOLLOW.pinned") is False and not before["pill"]
    js('window.__engine({type: "partial", gen: 7, text: "I am saying something new"})')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} scrolled up + live partial: position kept, pill shown"] = _same(p, before) and p["top"] == before["top"] and p["pill"]
    js('__r7msg({role: "user", text: "I am saying something new, final", via: "voice"})')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} scrolled up + final user message: position kept, pill counts 1"] = (
        _same(p, before) and p["pill"] and "1" in p["pillText"] and not js('!!document.getElementById("partial-bubble")'))
    js('__r7msg({role: "assistant", kind: "speech", text: "A new reply " + "words ".repeat(30)})')
    js('__r7msg({role: "assistant", kind: "text", text: "Written part of the reply"})')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} scrolled up + assistant messages: position kept, pill counts 3"] = _same(p, before) and p["pill"] and "3" in p["pillText"]
    # content ABOVE the reading position grows (an earlier message re-rendered taller): the position is kept
    grown = js(f'(() => {{ const els = [...document.querySelectorAll("#messages [data-k]")]; const at = els.findIndex((e) => e.dataset.k === "{before["k"]}");'
               ' const prev = els.slice(0, at).reverse().find((e) => e.getBoundingClientRect().height > 0 && /^[0-9]+$/.test(e.dataset.k)'
               ' && S.chat.messages[Number(e.dataset.k)] && ["speech", undefined].includes(S.chat.messages[Number(e.dataset.k)].kind));'
               ' if (!prev) return -1; const i = Number(prev.dataset.k); const m = Object.assign({}, S.chat.messages[i]); m.text = m.text + " longer".repeat(120);'
               ' window.__engine({type: "message_update", chat_id: S.chat.id, index: i, message: m}); return i; })()')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} scrolled up + content above grows: same message at the same place"] = _same(p, before) and p["top"] != before["top"]
    if not out[f"{prefix} scrolled up + content above grows: same message at the same place"]:
        print("DEBUG above", grown, before, p, flush=True)
    js('__engine({type: "turn_done", chat_id: S.chat.id})')
    time.sleep(0.2)
    p = pos()
    out[f"{prefix} scrolled up + content below shrinks (typing dots gone): position kept"] = _same(p, before)
    js('document.querySelector(".composer-wrap .follow-pill").click()')
    time.sleep(1.3)
    p = pos()
    out[f"{prefix} the pill jumps to the latest and hides"] = p["dist"] <= 2 and not p["pill"] and js("FOLLOW.pinned") is True
    js('__r7msg({role: "user", text: "Another one", via: "voice"})')
    js('window.__engine({type: "partial", gen: 8, text: "and live words at the bottom"})')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} at bottom + new message and partial: follows"] = p["dist"] <= 2 and not p["pill"]
    js('__engine({type: "turn_done", chat_id: S.chat.id}); document.getElementById("partial-bubble") && document.getElementById("partial-bubble").remove()')
    # a typed message scrolls to the bottom
    js('document.getElementById("scroll").scrollTop = 400')
    time.sleep(0.4)
    js('window.__r7send = api.send_text; api.send_text = () => Promise.resolve(true); document.getElementById("input").value = "typed hello"; send(); true')
    time.sleep(1.3)
    p = pos()
    js('api.send_text = window.__r7send; true')
    out[f"{prefix} sending a typed message scrolls to the bottom"] = p["dist"] <= 2 and js("FOLLOW.pinned") is True
    # per-chat saved position (5.4 background chats): save, leave, come back with 2 new replies
    js('document.getElementById("scroll").scrollTop = 500')
    time.sleep(0.4)
    before = pos()
    js('window.__r7saved = FOLLOW.save(); FOLLOW.toBottom(); true')
    time.sleep(0.3)
    js('FOLLOW.load(window.__r7saved, 2); true')
    time.sleep(0.3)
    p = pos()
    out[f"{prefix} a chat's saved position comes back, with its new replies on the pill"] = _same(p, before) and p["pill"] and "2" in p["pillText"]
    js('FOLLOW.toBottom(); true')
    time.sleep(0.2)
    return out


def agent_view_checks(win, engine, prefix="7.1"):
    """The full-screen helper agent view (desktop)."""
    import orchestrator
    js = win.evaluate_js
    out = {}
    ag = orchestrator.Agent("r7", "scroller", "root", 1, "Talk a lot", "why")
    ag.status, ag.created = "running", time.time() - 30
    for i in range(40):
        ag.log("text", f"Step {i}: " + "working on it " * 12)
    engine.hub.agents["r7"] = ag
    js(HELPERS)
    js('openAgentView("r7")')
    for _ in range(30):   # wait for the first render from api.get_agent
        time.sleep(0.2)
        if js('!!document.querySelector("#agent-view .av-msgs [data-k]") && document.querySelectorAll("#agent-view .av-msgs [data-k]").length >= 40'):
            break
    time.sleep(0.3)
    apos = 'JSON.stringify(__r7pos(document.querySelector("#agent-view .av-body"), document.querySelector("#agent-view .av-msgs"), document.querySelector("#agent-view .av-foot")))'
    p = json.loads(js(apos))
    out[f"{prefix} agent view opens at the bottom"] = p["dist"] <= 2 and p["h"] > 2 * p["ch"]
    if not out[f"{prefix} agent view opens at the bottom"]:
        print("DEBUG av", p, flush=True)
    js('document.querySelector("#agent-view .av-body").scrollTop = 500')
    time.sleep(0.4)
    before = json.loads(js(apos))
    for i in range(3):
        ag.log("text", f"New step {i}")
    js(f"window.__engine({json.dumps({'type': 'agents', 'tree': engine.hub.tree()})})")
    time.sleep(1.0)
    p = json.loads(js(apos))
    out[f"{prefix} agent view scrolled up + new messages: position kept, pill counts 3"] = _same(p, before) and p["pill"] and "3" in p["pillText"]
    js('document.querySelector("#agent-view .follow-pill").click()')
    time.sleep(1.3)
    p = json.loads(js(apos))
    out[f"{prefix} agent view pill jumps to the latest"] = p["dist"] <= 2 and not p["pill"]
    ag.log("text", "One more at the bottom")
    js(f"window.__engine({json.dumps({'type': 'agents', 'tree': engine.hub.tree()})})")
    time.sleep(1.0)
    p = json.loads(js(apos))
    out[f"{prefix} agent view at bottom: follows"] = p["dist"] <= 2 and not p["pill"]
    js("closeAgentView()")
    engine.hub.agents.pop("r7", None)
    return out
