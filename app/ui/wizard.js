// R6: first-run setup wizard. A full-window overlay over the app, shown when settings have no truthy
// setup_completed (and again from Settings > "Run setup again"). Backend: app/setup_wizard.py through
// the Api's wizard_* methods (Mac only; the phone never shows it). Uses index.html's globals at call
// time: api, S, fillSettings, renderFolder, renderState.
// 9.4: six friendly steps: Welcome, Claude sign-in, Permissions (mic, Accessibility, Screen Recording,
// re-checked live), Models (with sizes, progress and Retry; voice detection ships in the app), Test (a mic
// level meter, the live transcript, "Play test voice") and Finish (voice or typing, the workspace folder).
// "Skip setup" is on every step.
(function () {
  "use strict";
  const STEPS = ["Welcome", "Claude sign-in", "Permissions", "Models", "Test", "Finish"];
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
.wz-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--border-strong); flex: none; }
.wz-dot.ok { background: #2f9e5b; } .wz-dot.bad { background: var(--danger); } .wz-dot.wait { background: #d99a1e; }
.wz-opt { font-size: 11px; color: var(--text-3); font-weight: 400; margin-left: 4px; }
.wz-meter { height: 10px; border-radius: 6px; background: var(--surface-2); overflow: hidden; margin: 10px 0 4px; }
.wz-meter span { display: block; height: 100%; width: 0; background: var(--accent); transition: width .08s linear; }
.wz-btnrow { display: flex; gap: 8px; flex-wrap: wrap; margin: 6px 0; }
.wz-more { margin-top: 14px; } .wz-more summary { cursor: pointer; color: var(--text-2); font-size: 13px; }
.wz-skip { background: none; border: 0; color: var(--text-3); font-size: 13px; cursor: pointer; padding: 6px; }
.wz-skip:hover { color: var(--text-2); text-decoration: underline; }
`;

  let el, step = 0, rerun = false, st = null, timer = null, busy = false;
  let wsMsg = "", wsErr = false, voiceMsg = "", voiceErr = false, claudeWaiting = false;
  let headphones = null;      // Test step answer: true / false / null (not asked)
  let choices = {};           // Finish step: mode, path and the toggles under "More options"
  let level = 0, partial = "";

  const h = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const size = (n) => !n ? "" : n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB";
  const MIC = {
    authorized: ["Allowed", "ok"], denied: ["Denied: turn CVA on in System Settings", "bad"], restricted: ["Restricted by an admin", "bad"],
    not_determined: ["Not asked yet: macOS asks on the Test step", "wait"], unknown: ["Couldn't check", ""],
  };
  const KEYS = ["mute", "auto_listen", "barge_in", "full_access", "record_voice", "smart_turn", "auto_approve_helpers"];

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
    // live mic level and transcript for the Test step (the engine's own events)
    const prev = window.__engine;
    window.__engine = (ev) => { if (prev) prev(ev); onEngine(ev); };
  }

  function onEngine(ev) {
    if (!el || !el.classList.contains("open") || step !== 4 || !ev) return;
    if (ev.type === "level") {
      level = Math.max(0, Math.min(1, +ev.value || 0));
      const m = el.querySelector("#wz-meter span");
      if (m) m.style.width = Math.round(level * 100) + "%";
    } else if (ev.type === "partial" && st && st.voice && st.voice.state === "listening") {
      partial = ev.text || "";
      const tr = el.querySelector("#wz-transcript");
      if (tr) tr.textContent = partial;
    }
  }

  async function refresh(force) {
    try { st = await api.wizard_state(!!force); } catch (e) { console.error(e); }
  }

  // one poller per step: models downloading, the voice test listening, permissions / sign-in re-checks
  function poll(on) {
    clearInterval(timer); timer = null;
    if (!on) return;
    const every = step === 3 || step === 4 ? 500 : 1500;
    timer = setInterval(async () => {
      if (step === 1) { if (!claudeWaiting) return poll(false); await api.wizard_claude_check(); }
      await refresh(false);
      if (step === 1) { renderClaude(); if (st && st.claude && st.claude.logged_in) { claudeWaiting = false; poll(false); } return; }
      if (step === 2) return renderPerms();
      if (step === 3) { renderModels(); if (!st.models.some((m) => m.status === "downloading")) poll(false); return; }
      if (step === 4) { renderVoice(); if (!(st.voice && st.voice.state === "listening")) poll(false); }
    }, step === 1 ? 3000 : every);
  }

  // ------------------------------------------------------------ steps
  function body() {
    switch (step) {
      case 0: return `<h2>Welcome to CVA</h2><p class="wz-sub" style="margin-top:-6px">Claude Code Voice Agent</p>
        <p>Talk to Claude Code hands-free: it hears you, does the work on your Mac, and answers out loud.</p>
        <p>Setup takes about a minute: sign in, allow the microphone, download the speech models, test your
        voice and pick a folder. You can skip any step, and run it again later from Settings &gt; About.</p>`;
      case 1: return `<h2>Sign in to Claude</h2>
        <p>CVA uses Claude Code with your Claude account (Pro or Max) or an API key.</p>
        <div class="wz-row"><span class="wz-dot" id="wz-claude-dot"></span><div class="grow"><b>Claude Code</b>
          <small id="wz-claude-sub">Checking…</small></div>
          <button class="btn" data-act="claude-login" id="wz-claude-login">Sign in</button>
          <button class="btn" data-act="claude-check">Check again</button></div>
        <div class="wz-msg" id="wz-claude-msg"></div>`;
      case 2: return `<h2>Permissions</h2>
        <p>macOS asks for each one once. "Grant" opens the right page in System Settings; this page updates by itself.</p>
        <div id="wz-perms"></div>`;
      case 3: return `<h2>Speech models</h2>
        <p>Speech recognition and the voice run on this Mac, so they're downloaded once (about 2.9 GB).</p>
        <div id="wz-models"></div>
        <div class="wz-btnrow"><button class="btn" data-act="dl-all" id="wz-dl-all" hidden>Download all</button></div>`;
      case 4: return `<h2>Test your mic and voice</h2>
        <p>Press "Say something" and talk. The bar shows your mic level and your words appear below
        (they aren't sent to Claude). "Play test voice" plays CVA's voice.</p>
        <div class="wz-btnrow"><button class="btn primary" data-act="voice" id="wz-voice-btn">Say something</button>
          <button class="btn" data-act="play" id="wz-play-btn">Play test voice</button></div>
        <div class="wz-meter" id="wz-meter"><span></span></div>
        <div class="wz-transcript" id="wz-transcript"></div>
        <div class="wz-msg" id="wz-voice-msg"></div>
        <div class="wz-row"><div class="grow"><b>Using headphones?</b>
          <small>Then you can talk over Claude to stop it (barge-in). On speakers it's off to start with.</small></div>
          <span class="wz-seg"><button class="btn ${headphones === true ? "on" : ""}" data-act="hp-yes" id="wz-hp-yes">Yes</button>
          <button class="btn ${headphones === false ? "on" : ""}" data-act="hp-no" id="wz-hp-no">No</button></span></div>`;
      default: {
        const row = (key, title, sub, inverted) => `<div class="wz-row"><div class="grow"><b>${title}</b><small>${sub}</small></div>
          <label class="switch"><input type="checkbox" data-key="${key}" ${inverted ? "data-inv=1" : ""}
          ${(inverted ? !choices[key] : !!choices[key]) ? "checked" : ""}><span class="track"></span></label></div>`;
        return `<h2>Last step</h2>
          <div class="wz-row"><div class="grow"><b>How do you want to use CVA?</b>
            <small>Voice: talk and hear the replies. Typing: type and read; no mic, no speech. Switch any time.</small></div>
            <span class="wz-seg"><button class="btn ${choices.mode !== "typing" ? "on" : ""}" data-act="mode-voice" id="wz-mode-voice">Voice</button>
            <button class="btn ${choices.mode === "typing" ? "on" : ""}" data-act="mode-typing" id="wz-mode-typing">Typing</button></span></div>
          <div class="wz-row" style="display:block"><b>Workspace folder</b>
            <small>Claude works in this folder. It gets a <code>CLAUDE.md</code> and <code>.claude/</code>; existing files are never overwritten.</small>
            <div style="display:flex; gap:8px; margin-top:8px"><input class="wz-input" id="wz-path" spellcheck="false"
              value="${h(choices.path)}"><button class="btn" data-act="pick">Choose…</button></div>
            <div class="wz-msg ${wsErr ? "err" : ""}" id="wz-ws-msg">${h(wsMsg)}</div></div>
          <details class="wz-more"><summary>More options</summary>
            ${row("mute", "Speak replies", "Read Claude's answers aloud", true)}
            ${row("auto_listen", "Mic on at launch", "Start listening when the app opens")}
            ${row("barge_in", "Barge-in", "Talking over Claude stops it (echo cancellation on speakers)")}
            ${row("full_access", "Full access", "Claude may use every tool without asking")}
            ${row("auto_approve_helpers", "Auto-approve helper agents", "Start helper agents without asking first")}
            ${row("record_voice", "Keep my recordings", "Save each thing you say as audio")}
            ${row("smart_turn", "Smart end of turn", "Wait longer at pauses that sound unfinished")}
          </details>`;
      }
    }
  }

  function render() {
    const last = step === STEPS.length - 1;
    const next = last ? "Done" : step === 0 ? "Get started" : nextLabel();
    el.dataset.step = String(step + 1);
    el.innerHTML = `<div class="wz-card">
      ${rerun ? '<button class="icon-btn wz-close" data-act="close" title="Close setup">✕</button>' : ""}
      <div class="wz-progress">${STEPS.map((_, i) => `<i class="${i <= step ? "on" : ""}"></i>`).join("")}</div>
      <div class="wz-stepname">Step ${step + 1} of ${STEPS.length}: ${STEPS[step]}</div>
      <div class="wz-body">${body()}</div>
      <div class="wz-foot">${step > 0 ? '<button class="btn" data-act="back" id="wz-back">Back</button>' : ""}
        ${!last ? '<button class="wz-skip" data-act="skip-all" id="wz-skip-all">Skip setup</button>' : ""}
        <span class="spacer"></span>
        <button class="btn primary" data-act="next" id="wz-next" ${busy ? "disabled" : ""}>${next}</button></div></div>`;
    if (step === 1) renderClaude();
    if (step === 2) renderPerms();
    if (step === 3) renderModels();
    if (step === 4) renderVoice();
  }

  function nextLabel() {
    if (!st) return "Next";
    if (step === 1 && !(st.claude && st.claude.logged_in)) return "Skip for now";
    if (step === 3 && !st.models.every((m) => m.status === "done")) return "Skip for now";
    return "Next";
  }
  function setNext() { const nb = el.querySelector("#wz-next"); if (nb && step > 0 && step < STEPS.length - 1) nb.textContent = nextLabel(); }

  function renderClaude() {
    const cl = (st && st.claude) || {}, dot = el.querySelector("#wz-claude-dot"), sub = el.querySelector("#wz-claude-sub");
    if (!dot) return;
    dot.className = "wz-dot " + (cl.logged_in === true ? "ok" : cl.logged_in === false ? "bad" : "");
    dot.dataset.status = cl.logged_in === true ? "yes" : cl.logged_in === false ? "no" : "unknown";
    sub.textContent = cl.logged_in === true ? "Signed in" + (cl.plan ? ` (${cl.plan} plan)` : "") + ". You're all set."
      : cl.logged_in === false ? "Not signed in yet. “Sign in” opens a Terminal window that opens your browser."
      : (cl.error ? `Couldn't check the sign-in: ${cl.error}` : "Couldn't check the sign-in.");
    const lb = el.querySelector("#wz-claude-login");
    if (lb) lb.textContent = cl.logged_in === true ? "Sign in again" : "Sign in";
    const msg = el.querySelector("#wz-claude-msg");
    if (msg) msg.textContent = claudeWaiting && !cl.logged_in ? "Waiting for you to finish signing in in the browser… this page updates by itself." : "";
    setNext();
  }

  function renderPerms() {
    const box = el.querySelector("#wz-perms");
    if (!box || !st) return;
    const p = st.permissions || { mic: st.mic };
    const yes = (v) => v === true ? ["Allowed", "ok"] : v === false ? ["Not allowed", "bad"] : ["Couldn't check", ""];
    const rows = [
      ["mic", "Microphone", "Needed to hear you.", MIC[p.mic] || MIC.unknown, p.mic === "authorized", false],
      ["accessibility", "Accessibility", "Only for screen control (clicking and typing for you), which is off unless you turn it on.", yes(p.accessibility), p.accessibility === true, true],
      ["screen", "Screen Recording", "Only for screenshots when screen control is on.", yes(p.screen), p.screen === true, true],
    ];
    box.innerHTML = rows.map(([kind, title, sub, [label, cls], ok, optional]) => `<div class="wz-row" data-perm="${kind}" data-status="${ok ? "ok" : cls || "unknown"}">
      <span class="wz-dot ${cls}"></span><div class="grow"><b>${title}${optional ? '<span class="wz-opt">optional</span>' : ""}</b>
      <small>${sub} ${h(label)}.</small></div>
      ${ok ? "" : `<button class="btn" data-act="grant" data-kind="${kind}">Grant</button>`}</div>`).join("") +
      (p.mic === "denied" ? `<div class="wz-msg">In System Settings, turn on <b>${h(st.app_name || "CVA")}</b> under Microphone. If CVA isn't in the list, quit and reopen CVA.</div>` : "");
  }

  function renderModels() {
    const box = el.querySelector("#wz-models");
    if (!box || !st) return;
    box.innerHTML = st.models.map((m) => {
      const pct = m.status === "done" ? 100 : m.total ? Math.min(100, Math.round(100 * m.done / m.total)) : 0;
      const tag = m.bundled && m.status === "done" ? ["Included", "ok"]
        : { done: [m.cached ? "Already downloaded" : "Done", "ok"], downloading: [pct + "%", ""],
            error: ["Failed", "bad"], missing: ["Not downloaded", ""], checking: ["Checking…", ""] }[m.status] || [m.status, ""];
      const btn = m.bundled ? "" : m.status === "missing" ? `<button class="btn" data-act="dl" data-id="${m.id}">Download</button>`
                : m.status === "error" ? `<button class="btn" data-act="dl" data-id="${m.id}">Retry</button>` : "";
      return `<div class="wz-row" data-model="${m.id}" data-status="${m.status}"><div class="grow"><b>${h(m.name)}</b>
        <small>${h(m.repo)} · ${size(m.total)}${m.status === "downloading" ? ` · ${size(m.done) || "0 MB"} so far` : ""}</small>
        <div class="wz-bar"><span style="width:${pct}%"></span></div>
        ${m.error ? `<small class="wz-msg err">${h(m.error)}</small>` : ""}</div>
        <span class="wz-tag ${tag[1]}">${tag[0]}</span>${btn}</div>`;
    }).join("");
    const all = el.querySelector("#wz-dl-all");
    if (all) all.hidden = st.models.filter((m) => !m.bundled && (m.status === "missing" || m.status === "error")).length < 2;
    setNext();
  }

  function renderVoice() {
    if (!st) return;
    const v = st.voice || {};
    const tr = el.querySelector("#wz-transcript"), msg = el.querySelector("#wz-voice-msg"), btn = el.querySelector("#wz-voice-btn");
    if (!tr) return;
    tr.textContent = v.state === "listening" ? (partial || "Listening… say something.") : v.transcript || (v.state === "heard" ? "(nothing heard)" : "");
    const err = v.error || (voiceErr ? voiceMsg : "");
    msg.textContent = err || voiceMsg || (v.state === "heard" ? "Reply: " + v.reply : (!st.models_ready ? "Speech recognition isn't loaded yet: download the models first (or skip this step)." : ""));
    msg.className = "wz-msg" + (err ? " err" : "");
    btn.textContent = v.state === "listening" ? "Stop" : v.state === "heard" ? "Try again" : "Say something";
    if (v.state !== "listening") { const m = el.querySelector("#wz-meter span"); if (m) m.style.width = "0%"; }
  }

  // ------------------------------------------------------------ actions
  async function stopVoice() {
    if (st && st.voice && st.voice.state === "listening") await api.wizard_voice_test(false);
  }

  async function go(n) {
    if (step === 4) await stopVoice();
    poll(false);
    step = Math.max(0, Math.min(STEPS.length - 1, n));
    voiceMsg = ""; voiceErr = false; partial = "";
    if (step >= 1 && step <= 3) await refresh(step !== 2);
    render();
    if (step === 2) poll(true);                              // permissions: re-checked live
    if (step === 3 && st && st.models.some((m) => m.status === "downloading")) poll(true);
  }

  async function next() {
    if (busy) return;
    if (step === 4 && headphones !== null) choices.barge_in = headphones;
    if (step === STEPS.length - 1) return finish();
    return go(step + 1);
  }

  async function setupWorkspace() {
    const input = el.querySelector("#wz-path");
    const path = ((input && input.value) || choices.path || "").trim();
    choices.path = path;
    let res;
    try { res = await api.wizard_init_workspace(path); } catch (e) { res = { error: String(e) }; }
    if (res && res.needs_choice && window.askWorkspaceChange) {   // R7: copy / move / fresh / cancel
      const mode = await window.askWorkspaceChange(res);
      if (!mode) { wsMsg = "Cancelled: the workspace folder is unchanged."; wsErr = false; return false; }
      try { res = await api.wizard_init_workspace(path, mode); } catch (e) { res = { error: String(e) }; }
    }
    if (res.cancelled) { wsMsg = "Cancelled."; wsErr = false; return false; }
    if (res.error) { wsMsg = res.error; wsErr = true; return false; }
    wsErr = false; wsMsg = "";
    if (res.settings) { S.settings = res.settings; if (window.renderFolder) renderFolder(); }
    return true;
  }

  async function finish() {
    busy = true; render();
    try {
      if (!(await setupWorkspace())) return;
      const pick = { mode: choices.mode === "typing" ? "typing" : "voice" };
      KEYS.forEach((k) => pick[k] = !!choices[k]);
      S.settings = await api.wizard_finish(pick);
      close();
    } finally { busy = false; if (el.classList.contains("open")) render(); }
  }

  async function skipAll() {
    await stopVoice();
    if (!rerun) await setupWorkspace();     // first run: the default folder still gets set up
    const pick = {};
    KEYS.forEach((k) => pick[k] = !!choices[k]);
    S.settings = await api.wizard_finish(pick);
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
    if (act === "skip-all") return skipAll();
    if (act === "close") { await stopVoice(); return close(); }
    if (act === "pick") {
      const cur = el.querySelector("#wz-path").value;
      const p = await api.wizard_pick_folder(cur);
      if (p) { choices.path = p; el.querySelector("#wz-path").value = p; }
      return;
    }
    if (act === "dl") { await api.wizard_download(b.dataset.id); await refresh(false); renderModels(); return poll(true); }
    if (act === "dl-all") {
      for (const m of st.models) if (!m.bundled && (m.status === "missing" || m.status === "error")) await api.wizard_download(m.id);
      await refresh(false); renderModels(); return poll(true);
    }
    if (act === "grant") { await api.wizard_open_pane(b.dataset.kind); return; }
    if (act === "claude-login") { const r = await api.wizard_claude_login(); claudeWaiting = !!(r && r.ok);
      if (r && r.error) { const m = el.querySelector("#wz-claude-msg"); if (m) { m.textContent = r.error; m.className = "wz-msg err"; } return; }
      renderClaude(); return poll(true); }
    if (act === "claude-check") { await api.wizard_claude_check(); await refresh(false); return renderClaude(); }
    if (act === "voice") {
      const listening = st && st.voice && st.voice.state === "listening";
      partial = ""; voiceMsg = ""; voiceErr = false;
      await api.wizard_voice_test(!listening);
      await refresh(false); renderVoice();
      return poll(true);
    }
    if (act === "play") {
      const r = await api.wizard_play_voice();
      voiceErr = !(r && r.ok); voiceMsg = r && r.ok ? "Playing: “" + r.text + "”" : (r && r.error) || "The voice couldn't play.";
      return renderVoice();
    }
    if (act === "hp-yes" || act === "hp-no") {
      headphones = act === "hp-yes";
      choices.barge_in = headphones;
      el.querySelector("#wz-hp-yes").classList.toggle("on", headphones);
      el.querySelector("#wz-hp-no").classList.toggle("on", !headphones);
    }
    if (act === "mode-voice" || act === "mode-typing") {
      choices.mode = act === "mode-typing" ? "typing" : "voice";
      el.querySelector("#wz-mode-voice").classList.toggle("on", choices.mode === "voice");
      el.querySelector("#wz-mode-typing").classList.toggle("on", choices.mode === "typing");
    }
  }

  function onChange(e) {
    const i = e.target;
    if (i.dataset && i.dataset.key) choices[i.dataset.key] = i.dataset.inv ? !i.checked : i.checked;
    if (i.id === "wz-path") choices.path = i.value;
  }

  async function open(again) {
    if (window.__PHONE && !again) return;   // the first-run setup opens on the Mac; "Run setup again" works from the phone too
    if (!el) build();
    rerun = !!again;
    step = 0; wsMsg = ""; wsErr = false; headphones = null; claudeWaiting = false; voiceMsg = ""; partial = "";
    await refresh(false);
    const s = S.settings || {};
    // first run: the new default folder and the recommended settings; again: what's set now
    const base = rerun ? s : Object.assign({}, s, (st && st.recommended) || {});
    choices = {};
    KEYS.forEach((k) => choices[k] = !!base[k]);
    if (rerun) choices.record_voice = s.record_voice !== false;
    choices.mode = s.mode === "typing" ? "typing" : "voice";
    choices.path = rerun ? s.cwd : ((st && st.default_workspace) || s.cwd);
    el.classList.add("open");
    render();
  }

  window.Wizard = {
    open, close, next, back: () => go(step - 1), goto: (n) => go(n - 1),
    isOpen: () => !!el && el.classList.contains("open"),
    step: () => step + 1,
  };
})();
