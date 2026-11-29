// R6: first-run setup wizard. A full-window overlay over the app, shown when settings have no truthy
// setup_completed (and again from Settings > "Run setup again"). Backend: app/setup_wizard.py through
// the Api's wizard_* methods (Mac only; the phone never shows it). Uses index.html's globals at call
// time: api, S, fillSettings, renderFolder, renderState.
(function () {
  "use strict";
  const STEPS = ["Welcome", "Workspace", "Models", "Permissions", "Voice test", "Settings", "Done"];
  const css = `
#wizard { position: fixed; inset: 0; z-index: 1000; background: var(--bg); display: none; overflow-y: auto; }
#wizard.open { display: flex; align-items: flex-start; justify-content: center; }
.wz-card { width: min(620px, calc(100vw - 40px)); margin: 6vh 0 40px; background: var(--surface);
  border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); padding: 26px 30px 22px; position: relative; }
.wz-progress { display: flex; gap: 6px; margin-bottom: 6px; }
.wz-progress i { flex: 1; height: 4px; border-radius: 4px; background: var(--border); }
.wz-progress i.on { background: var(--accent); }
.wz-stepname { font-size: 12px; color: var(--text-3); margin-bottom: 18px; }
.wz-card h2 { font: 500 24px/1.25 var(--serif); margin: 0 0 8px; }
.wz-card p { color: var(--text-2); margin: 0 0 14px; }
.wz-body { min-height: 230px; }
.wz-row { display: flex; align-items: center; gap: 10px; padding: 12px 0; border-bottom: 1px solid var(--border); }
.wz-row:last-child { border-bottom: 0; }
.wz-row .grow { flex: 1; min-width: 0; }
.wz-row b { display: block; font-weight: 500; font-size: 14px; }
.wz-row small { color: var(--text-3); font-size: 12.5px; display: block; }
.wz-input { width: 100%; font: 13.5px ui-monospace, "SF Mono", Menlo, monospace; padding: 8px 10px; border-radius: 9px;
  border: 1px solid var(--border-strong); background: var(--surface-2); color: var(--text); }
.wz-bar { height: 6px; border-radius: 6px; background: var(--surface-2); overflow: hidden; margin-top: 6px; }
.wz-bar span { display: block; height: 100%; width: 0; background: var(--accent); transition: width .3s; }
.wz-tag { font-size: 12px; padding: 2px 9px; border-radius: 999px; background: var(--surface-2); color: var(--text-2); white-space: nowrap; }
.wz-tag.ok { background: var(--accent-soft); color: var(--accent); }
.wz-tag.bad { background: var(--danger-soft); color: var(--danger); }
.wz-msg { font-size: 13px; color: var(--text-2); margin-top: 10px; white-space: pre-line; }
.wz-msg.err { color: var(--danger); }
.wz-transcript { margin: 12px 0; padding: 12px 14px; border-radius: 12px; background: var(--user-bubble); min-height: 46px; }
.wz-seg { display: inline-flex; gap: 6px; }
.wz-seg .btn.on, .wz-foot .btn.primary { background: var(--accent); color: var(--accent-text); border-color: transparent; }
.wz-foot { display: flex; gap: 8px; align-items: center; margin-top: 20px; }
.wz-foot .spacer { flex: 1; }
.wz-close { position: absolute; top: 14px; right: 14px; }
.wz-card .btn:disabled { opacity: .5; cursor: default; }
`;
  let el, step = 0, rerun = false, st = null, timer = null, busy = false;
  let wsMsg = "", wsErr = false;
  let headphones = null;      // step 5 answer: true / false / null (not asked)
  let choices = {};           // step 6 toggles

  const h = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const size = (n) => !n ? "" : n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB";
  const MIC = {
    authorized: ["Allowed", "ok"], denied: ["Denied", "bad"], restricted: ["Restricted", "bad"],
    not_determined: ["Not asked yet", ""], unknown: ["Unknown", ""],
  };

  function build() {
    const style = document.createElement("style");
    style.textContent = css;
    document.head.appendChild(style);
    el = document.createElement("div");
    el.id = "wizard";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-label", "Setup");
    document.body.appendChild(el);
    el.addEventListener("click", onClick);
    el.addEventListener("change", onChange);
  }

  async function refresh(force) {
    try { st = await api.wizard_state(!!force); } catch (e) { console.error(e); }
  }

  function poll(on) {
    clearInterval(timer); timer = null;
    if (on) timer = setInterval(async () => {
      await refresh(false);
      if (step === 2) renderModels();
      if (step === 4) renderVoice();
      const listening = st && st.voice && st.voice.state === "listening";
      const downloading = st && st.models.some((m) => m.status === "downloading");
      if (!(step === 2 && downloading) && !(step === 4 && listening)) poll(false);
    }, 500);
  }

  // ------------------------------------------------------------ steps
  function body() {
    switch (step) {
      case 0: return `<h2>Welcome to CVA</h2><p class="wz-sub" style="margin-top:-6px">Claude Code Voice Agent</p>
        <p>Talk to Claude Code on this Mac. It answers out loud and can start helper agents for longer jobs.</p>
        <p>This takes a minute: pick a workspace folder, get the speech models, check the microphone,
        try your voice and choose a few settings. You can run it again later from Settings.</p>`;
      case 1: return `<h2>Choose a workspace folder</h2>
        <p>The assistant works in this folder. It gets a <code>CLAUDE.md</code> with its instructions, plus
        <code>.claude/agents</code> and <code>.claude/skills</code>. Files that already exist are never overwritten.</p>
        <div class="wz-row"><div class="grow"><input class="wz-input" id="wz-path" spellcheck="false"
          value="${h(choices.path)}"></div><button class="btn" data-act="pick">Choose…</button></div>
        <div class="wz-msg ${wsErr ? "err" : ""}" id="wz-ws-msg">${h(wsMsg)}</div>`;
      case 2: return `<h2>Download the speech models</h2>
        <p>Speech recognition and the voice run on this Mac. Models already on disk are marked done.</p>
        <div id="wz-models"></div>`;
      case 3: return `<h2>Permissions and sign-in</h2>
        <p>The app needs the microphone to hear you. macOS asks the first time the mic turns on; if it was
        denied, allow "${h((st && st.app_name) || "CVA")}" (or Python) in System Settings.</p>
        <div class="wz-row"><div class="grow"><b>Microphone</b><small>Privacy &amp; Security &gt; Microphone</small></div>
          <span class="wz-tag" id="wz-mic"></span>
          <button class="btn" data-act="mic-settings">Open System Settings</button>
          <button class="btn" data-act="mic-check">Check again</button></div>
        <div class="wz-row"><div class="grow"><b>Claude Code</b><small id="wz-claude-sub">Sign in once with your Claude account
          (a Terminal window opens your browser).</small></div>
          <span class="wz-tag" id="wz-claude"></span>
          <button class="btn" data-act="claude-login" id="wz-claude-login">Sign in</button>
          <button class="btn" data-act="claude-check">Check again</button></div>`;
      case 4: return `<h2>Try your voice</h2>
        <p>Press the button and say a sentence. It shows here (it isn't sent to Claude) and you hear a short reply.</p>
        <button class="btn" data-act="voice" id="wz-voice-btn">Speak a sentence</button>
        <div class="wz-transcript" id="wz-transcript"></div>
        <div class="wz-msg" id="wz-voice-msg"></div>
        <div class="wz-row"><div class="grow"><b>Using headphones?</b>
          <small>You can talk over Claude to stop it (barge-in). It's most reliable with headphones; on speakers the app uses Apple's echo cancellation so the mic doesn't hear Claude's voice.</small></div>
          <span class="wz-seg"><button class="btn ${headphones === true ? "on" : ""}" data-act="hp-yes" id="wz-hp-yes">Yes</button>
          <button class="btn ${headphones === false ? "on" : ""}" data-act="hp-no" id="wz-hp-no">No</button></span></div>`;
      case 5: {
        const row = (key, title, sub, inverted) => `<div class="wz-row"><div class="grow"><b>${title}</b><small>${sub}</small></div>
          <label class="switch"><input type="checkbox" data-key="${key}" ${inverted ? "data-inv=1" : ""}
          ${(inverted ? !choices[key] : !!choices[key]) ? "checked" : ""}><span class="track"></span></label></div>`;
        return `<h2>Settings</h2><p>Recommended to start with. All of these can be changed later in Settings.</p>
          ${row("mute", "Speak replies", "Read Claude's answers aloud", true)}
          ${row("auto_listen", "Mic on at launch", "Start listening when the app opens")}
          ${row("barge_in", "Barge-in", "Talking over Claude stops it (echo cancellation on speakers)")}
          ${row("full_access", "Full access", "Claude may use every tool without asking")}
          ${row("auto_approve_helpers", "Auto-approve helper agents", "Start helper agents without asking first")}
          ${row("record_voice", "Keep my recordings", "Save each thing you say as audio")}
          ${row("smart_turn", "Smart end of turn", "Wait longer at pauses that sound unfinished")}`;
      }
      default: return `<h2>All set</h2>
        <p>Your workspace is <code>${h((st && st.cwd) || choices.path)}</code>. Say hello, or type below.</p>
        <p>To change anything later, open Settings (⌘,). "Run setup again" is at the bottom.</p>`;
    }
  }

  function render() {
    const last = step === STEPS.length - 1;
    const modelsDone = st && st.models.every((m) => m.status === "done");
    const next = last ? "Open the chat" : step === 0 ? "Get started" : (step === 2 && !modelsDone) ? "Skip for now" : "Next";
    el.dataset.step = String(step + 1);
    el.innerHTML = `<div class="wz-card">
      ${rerun ? '<button class="icon-btn wz-close" data-act="close" title="Close setup">✕</button>' : ""}
      <div class="wz-progress">${STEPS.map((_, i) => `<i class="${i <= step ? "on" : ""}"></i>`).join("")}</div>
      <div class="wz-stepname">Step ${step + 1} of ${STEPS.length}: ${STEPS[step]}</div>
      <div class="wz-body">${body()}</div>
      <div class="wz-foot">${step > 0 && !last ? '<button class="btn" data-act="back" id="wz-back">Back</button>' : ""}
        <span class="spacer"></span>
        <button class="btn primary" data-act="next" id="wz-next" ${busy ? "disabled" : ""}>${next}</button></div></div>`;
    if (step === 2) renderModels();
    if (step === 3) renderMic();
    if (step === 4) renderVoice();
  }

  function renderModels() {
    const box = el.querySelector("#wz-models");
    if (!box || !st) return;
    box.innerHTML = st.models.map((m) => {
      const pct = m.status === "done" ? 100 : m.total ? Math.min(100, Math.round(100 * m.done / m.total)) : 0;
      const tag = { done: [m.cached ? "Already downloaded" : "Done", "ok"], downloading: [pct + "%", ""],
                    error: ["Failed", "bad"], missing: ["Not downloaded", ""], checking: ["Checking…", ""] }[m.status] || [m.status, ""];
      const btn = m.status === "missing" ? `<button class="btn" data-act="dl" data-id="${m.id}">Download</button>`
                : m.status === "error" ? `<button class="btn" data-act="dl" data-id="${m.id}">Retry</button>` : "";
      return `<div class="wz-row" data-model="${m.id}" data-status="${m.status}"><div class="grow"><b>${h(m.name)}</b>
        <small>${h(m.repo)} · ${size(m.total)}${m.status === "downloading" ? ` · ${size(m.done) || "0 MB"} so far` : ""}</small>
        <div class="wz-bar"><span style="width:${pct}%"></span></div>
        ${m.error ? `<small class="wz-msg err">${h(m.error)}</small>` : ""}</div>
        <span class="wz-tag ${tag[1]}">${tag[0]}</span>${btn}</div>`;
    }).join("");
    const nb = el.querySelector("#wz-next");
    if (nb) nb.textContent = st.models.every((m) => m.status === "done") ? "Next" : "Skip for now";
  }

  function renderMic() {
    const t = el.querySelector("#wz-mic");
    if (!t || !st) return;
    const [label, cls] = MIC[st.mic] || MIC.unknown;
    t.textContent = label; t.className = "wz-tag " + cls; t.dataset.status = st.mic;
    const c = el.querySelector("#wz-claude"), cl = (st && st.claude) || {};
    if (!c) return;
    const [cLabel, cCls] = cl.logged_in === true ? ["Signed in" + (cl.plan ? ` (${cl.plan})` : ""), "ok"]
      : cl.logged_in === false ? ["Not signed in", "bad"] : ["Unknown", ""];
    c.textContent = cLabel; c.className = "wz-tag " + cCls;
    c.dataset.status = cl.logged_in === true ? "yes" : cl.logged_in === false ? "no" : "unknown";
    const lb = el.querySelector("#wz-claude-login");
    if (lb) lb.textContent = cl.logged_in === true ? "Sign in again" : "Sign in";
    const sub = el.querySelector("#wz-claude-sub");
    if (sub && cl.error && cl.logged_in == null) sub.textContent = cl.error;
  }

  function renderVoice() {
    if (!st) return;
    const v = st.voice || {};
    const tr = el.querySelector("#wz-transcript"), msg = el.querySelector("#wz-voice-msg"), btn = el.querySelector("#wz-voice-btn");
    if (!tr) return;
    tr.textContent = v.state === "listening" ? "Listening… say a sentence." : v.transcript || (v.state === "heard" ? "(nothing heard)" : "");
    msg.textContent = v.error || (v.state === "heard" ? "Reply: " + v.reply : !st.models_ready ? "Speech recognition isn't loaded yet." : "");
    msg.className = "wz-msg" + (v.error ? " err" : "");
    btn.textContent = v.state === "listening" ? "Cancel" : v.state === "heard" ? "Try again" : "Speak a sentence";
  }

  // ------------------------------------------------------------ actions
  async function go(n) {
    if (step === 4 && st && st.voice && st.voice.state === "listening") await api.wizard_voice_test(false);
    step = Math.max(0, Math.min(STEPS.length - 1, n));
    if (step === 2 || step === 3) await refresh(true);
    render();
    if (step === 2) poll(true);
  }

  async function next() {
    if (busy) return;
    if (step === 1) {
      const path = (el.querySelector("#wz-path").value || "").trim();
      choices.path = path;
      busy = true; render();
      let res;
      try { res = await api.wizard_init_workspace(path); } catch (e) { res = { error: String(e) }; }
      if (res && res.needs_choice && window.askWorkspaceChange) {   // R7: copy / move / fresh / cancel
        const mode = await window.askWorkspaceChange(res);
        if (!mode) { busy = false; wsMsg = "Cancelled: the workspace folder is unchanged."; wsErr = false; render(); return; }
        try { res = await api.wizard_init_workspace(path, mode); } catch (e) { res = { error: String(e) }; }
      }
      busy = false;
      if (res.cancelled) { wsMsg = "Cancelled."; render(); return; }
      if (res.error) { wsMsg = res.error; wsErr = true; render(); return; }
      wsErr = false;
      wsMsg = (res.created_folder ? "Created the folder. " : "") +
              (res.created.length ? `Added ${res.created.length} item(s) from the template.` : "Everything was already there.") +
              (res.kept.length ? ` Kept ${res.kept.length} existing file(s) as they were.` : "");
      if (res.settings) { S.settings = res.settings; if (window.renderFolder) renderFolder(); }
      return go(2);
    }
    if (step === 4 && headphones !== null) choices.barge_in = headphones;
    if (step === STEPS.length - 1) return finish();
    return go(step + 1);
  }

  async function finish() {
    busy = true; render();
    const pick = {};
    ["mute", "auto_listen", "barge_in", "full_access", "record_voice", "smart_turn", "auto_approve_helpers"].forEach((k) => pick[k] = !!choices[k]);
    try {
      S.settings = await api.wizard_finish(pick);
    } finally { busy = false; }
    close();
  }

  function close() {
    poll(false);
    el.classList.remove("open");
    if (window.fillSettings) fillSettings();
    if (window.renderFolder) renderFolder();
    if (window.renderState) renderState();
    const input = document.getElementById("input");
    if (input) input.focus();
  }

  async function onClick(e) {
    const b = e.target.closest("[data-act]");
    if (!b || b.disabled) return;
    const act = b.dataset.act;
    if (act === "next") return next();
    if (act === "back") return go(step - 1);
    if (act === "close") { if (st && st.voice && st.voice.state === "listening") await api.wizard_voice_test(false); return close(); }
    if (act === "pick") {
      const cur = el.querySelector("#wz-path").value;
      const p = await api.wizard_pick_folder(cur);
      if (p) { choices.path = p; el.querySelector("#wz-path").value = p; }
      return;
    }
    if (act === "dl") { await api.wizard_download(b.dataset.id); await refresh(false); renderModels(); return poll(true); }
    if (act === "mic-settings") return api.wizard_open_mic_settings();
    if (act === "mic-check") { await refresh(false); return renderMic(); }
    if (act === "claude-login") { await api.wizard_claude_login(); return; }
    if (act === "claude-check") { await api.wizard_claude_check(); await refresh(false); return renderMic(); }
    if (act === "voice") {
      const listening = st && st.voice && st.voice.state === "listening";
      await api.wizard_voice_test(!listening);
      await refresh(false); renderVoice();
      return poll(true);
    }
    if (act === "hp-yes" || act === "hp-no") {
      headphones = act === "hp-yes";
      choices.barge_in = headphones;
      el.querySelector("#wz-hp-yes").classList.toggle("on", headphones);
      el.querySelector("#wz-hp-no").classList.toggle("on", !headphones);
    }
  }

  function onChange(e) {
    const i = e.target;
    if (i.dataset && i.dataset.key) choices[i.dataset.key] = i.dataset.inv ? !i.checked : i.checked;
    if (i.id === "wz-path") choices.path = i.value;
  }

  async function open(again) {
    if (window.__PHONE) return;        // setup is Mac-only
    if (!el) build();
    rerun = !!again;
    step = 0; wsMsg = ""; wsErr = false; headphones = null;
    await refresh(false);
    const s = S.settings || {};
    // first run: the new default folder and the recommended settings; again: what's set now
    const base = rerun ? s : Object.assign({}, s, (st && st.recommended) || {});
    choices = {};
    ["mute", "auto_listen", "barge_in", "full_access", "record_voice", "smart_turn", "auto_approve_helpers"].forEach((k) => choices[k] = !!base[k]);
    if (rerun) choices.record_voice = s.record_voice !== false;
    choices.path = rerun ? s.cwd : ((st && st.default_workspace) || s.cwd);
    el.classList.add("open");
    render();
  }

  window.Wizard = {
    open, close, next, back: () => go(step - 1),
    isOpen: () => !!el && el.classList.contains("open"),
    step: () => step + 1,
  };
})();
