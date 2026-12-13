// 11.1a: the phone runs the SAME UI as the Mac window (index.html and its scripts). app/web_server.py
// loads this file first; it stands in for pywebview:
//   window.pywebview.api.<name>(...)  -> POST /rpc {method, args, rid} (retried on network errors with the
//                                        same request id, so nothing runs twice on the Mac)
//   window.__engine(event)            <- ONE Server-Sent Events stream (/events) with event ids: a reconnect
//                                        gets what it missed, or "resync" (reload the state); big events
//                                        come as {type: "_big", url} and are fetched (gzipped), in order
//   spoken replies                    <- {type: "speech", url} events: short AAC clips played in order
//   the mic button                    -> hands-free voice chat: the phone's mic streams to the Mac's speech
//                                        recognition (POST /audio/in, ~200 ms int16 chunks); the Mac mic
//                                        pauses meanwhile and comes back when the phone stops or vanishes
// Mac-only bits are mapped where it makes sense: a folder picker asks for a path, links open on the phone.
(function () {
  "use strict";
  window.__PHONE = true;
  const MUTE = /[?&]mute=1\b/.test(location.search);      // tests: never any sound
  const CID = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  const HDR = { "X-CVA-Client": CID };
  const HB_MS = 15000;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const $ = (id) => document.getElementById(id);
  const ui = () => (typeof S !== "undefined" ? S : null);   // index.html's state (a global `let`, not on window)
  const engine = (ev) => { try { if (window.__engine) window.__engine(ev); } catch (e) { console.error(e); } };

  function fetchT(url, opts, ms) {   // fetch with a time limit (a request on a dead link never ends)
    const ac = new AbortController(), t = setTimeout(() => ac.abort(), ms);
    return fetch(url, { credentials: "same-origin", ...opts, signal: ac.signal }).finally(() => clearTimeout(t));
  }
  function heartbeat() {
    fetch("/alive", { method: "POST", credentials: "same-origin", headers: HDR, keepalive: true }).catch(() => {});
  }
  setInterval(heartbeat, HB_MS);
  function post(path, body, ms) {
    return fetchT(path, { method: "POST", headers: { "Content-Type": "application/json", ...HDR },
      body: JSON.stringify(body || {}) }, ms || 15000);
  }
  function toast(text, title) {
    if (window.toast) { try { window.toast({ title: title || "Phone", text }); return; } catch (e) {} }
    console.log(text);
  }

  // ------------------------------------------------------------ calls to the Mac
  let rpcSeq = 0;
  const SLOW = new Set(["update_check", "update_start", "stt_test", "stt_search", "refresh_tools", "phone_setup_https",
    "wizard_claude_check", "wizard_claude_login", "wizard_init_workspace", "change_workspace", "feedback_diagnostics"]);
  async function rpc(method, args) {
    const body = JSON.stringify({ method, args, rid: CID + "-" + (++rpcSeq) });
    const ms = (SLOW.has(method) ? 180000 : 45000) + body.length / 20;   // photos get more time on a slow link
    let err = null;
    for (let attempt = 0; attempt < 4; attempt++) {
      if (attempt) await sleep(600 * 2 ** (attempt - 1));
      let r;
      try {
        r = await fetchT("/rpc", { method: "POST", headers: { "Content-Type": "application/json", ...HDR }, body }, ms);
      } catch (e) { err = e; continue; }
      const j = await r.json().catch(() => ({}));
      if (r.status === 502 || r.status === 503 || r.status === 504) { err = new Error(r.statusText); continue; }
      if (!r.ok) throw new Error(j.error || r.statusText);
      return j.result;
    }
    throw new Error("Can't reach the Mac (" + ((err && err.message) || "network") + ")");
  }
  function askPath(start) {   // the Mac's folder dialog can't show on the phone: type the path
    const cur = start || (ui() && ui().settings && ui().settings.cwd) || "";
    const p = window.prompt("Folder on the Mac (full path, e.g. /Users/you/Projects/app):", cur);
    return p && p.trim() ? p.trim() : null;
  }
  const LOCAL = {
    set_listening: (on) => setPhoneMic(!!on),
    open_url: (url) => { if (/^https:\/\//.test(String(url || ""))) window.open(url, "_blank", "noopener"); return null; },
    choose_folder: () => askPath(),
    wizard_pick_folder: (start) => askPath(start),
    set_ui_playing: () => null,          // a recording plays on the phone, not near the Mac's mic
    get_state: async () => {
      hold++;                            // events that arrive meanwhile wait for the state (no gaps, no doubles)
      try {
        const st = await rpc("get_state", []);
        if (st) { st.listening = micOn; snapChat = st.chat ? { id: st.chat.id, n: (st.chat.messages || []).length } : null; }
        return st;
      } finally { setTimeout(() => { hold--; pump(); }, 0); }   // after the caller applied it
    },
  };
  const api = new Proxy({}, { get: (_t, name) => (...args) =>
    (LOCAL[name] ? Promise.resolve(LOCAL[name](...args)) : rpc(String(name), args)) });
  window.pywebview = { api };

  // ------------------------------------------------------------ events from the Mac, in order
  let inbox = [], hold = 0, pumping = false, snapChat = null;
  function receive(ev) { inbox.push(ev); pump(); }
  async function pump() {
    if (pumping) return;
    pumping = true;
    try {
      while (inbox.length && !hold) {
        let ev = inbox.shift();
        if (ev.type === "_big") {
          ev = await fetchBig(ev);
          if (!ev) { resync(); continue; }
        }
        deliver(ev);
      }
    } finally { pumping = false; }
  }
  async function fetchBig(ev) {
    for (let i = 0; i < 4; i++) {
      try {
        const r = await fetchT(ev.url, {}, 60000);
        if (r.status === 404) return null;      // too old: reload the state instead
        if (r.ok) return await r.json();
      } catch (e) {}
      await sleep(500 * 2 ** i);
    }
    return null;
  }
  function deliver(ev) {
    switch (ev.type) {
      case "speech": playClip(ev); return;
      case "speech_stop": stopAudio(); return;
      case "speech_end": return;
      case "_resync": resync(); return;
      case "level": if (micOn) return; break;     // the phone shows its own mic level
      case "phone_mic":
        if (!ev.on && micOn) { stopCapture(); toast("Voice chat ended" + (ev.why ? ": " + ev.why : "") + ".", "Voice chat"); }
        return;
      case "status":        // the Mac reports ITS mic; on the phone it's the phone's voice chat that counts
        ev.listening = micOn;
        if (!micOn && (ev.state === "listening" || ev.state === "hearing")) ev.state = "idle";
        if (micOn && ev.state === "idle") ev.state = "listening";
        break;
      case "message":       // already in the state this page just loaded
        if (snapChat && ev.chat_id === snapChat.id && typeof ev.index === "number" && ev.index < snapChat.n) return;
        break;
      case "chat": snapChat = null; break;
    }
    engine(ev);
  }
  let resyncing = false;
  async function resync() {
    if (resyncing) return;
    resyncing = true;
    try { if (window.__resync) await window.__resync(); } finally { resyncing = false; }
  }

  // ------------------------------------------------------------ the link: one EventSource and a watchdog
  // Phones often lose a connection without either side noticing (screen locked, Wi-Fi <-> cellular,
  // Tailscale path change), and iOS gives up on an EventSource after an HTTP error instead of retrying.
  const DEAD_MS = 35000;                 // the server pings every 15 s
  let es = null, lastId = "", lastSeen = Date.now(), backoff = 1000, retryTimer = null, opens = 0;
  let downSince = 0, pill = null, pillT = null;
  function showPill() {
    pillT = null;
    if (!downSince) return;
    if (!pill) {
      pill = document.createElement("div");
      pill.id = "phone-link"; pill.setAttribute("role", "status");
      pill.style.cssText = "position:fixed;top:calc(env(safe-area-inset-top,0px) + 6px);left:50%;transform:translateX(-50%);" +
        "z-index:9999;background:#333;color:#fff;font:13px -apple-system,system-ui,sans-serif;padding:6px 12px;" +
        "border-radius:14px;opacity:.92;pointer-events:none";
      document.body.appendChild(pill);
    }
    const d = Date.now() - downSince;
    pill.textContent = !navigator.onLine || d > 20000 ? "Offline: waiting for the Mac…" : "Reconnecting to the Mac…";
    pill.hidden = false;
    pillT = setTimeout(showPill, 2000);
  }
  function linkUp() { lastSeen = Date.now(); backoff = 1000; downSince = 0; if (pill) pill.hidden = true; }
  function linkDown() {   // short blips don't flicker: the pill shows after 2.5 s
    if (!downSince) downSince = Date.now();
    if (!pillT) pillT = setTimeout(showPill, 2500);
  }
  function openEvents() {
    clearTimeout(retryTimer); retryTimer = null;
    if (es) es.close();
    opens++;
    const src = es = new EventSource("/events?cid=" + CID + "&audio=" + (audioOn() ? 1 : 0) +
      (lastId ? "&last=" + encodeURIComponent(lastId) : ""));
    lastSeen = Date.now();
    const seen = (m) => { linkUp(); if (m && m.lastEventId) lastId = m.lastEventId; };
    src.onopen = () => linkUp();
    src.onmessage = (m) => {
      seen(m);
      let ev; try { ev = JSON.parse(m.data); } catch (e) { return; }
      receive(ev);
    };
    src.addEventListener("ping", () => linkUp());
    src.addEventListener("hello", seen);
    src.addEventListener("resync", (m) => { seen(m); inbox = []; resync(); });
    src.onerror = () => {
      if (src !== es) return;
      linkDown();
      if (src.readyState === 2) retryLater();   // CLOSED: the browser gave up; CONNECTING: it retries itself ...
      else setTimeout(() => { if (src === es && src.readyState !== 1) retryLater(); }, 5000);   // ... or not
    };
  }
  function retryLater() {
    if (retryTimer) return;
    const wait = backoff * (0.75 + Math.random() / 2);
    backoff = Math.min(backoff * 2, 15000);
    retryTimer = setTimeout(() => { retryTimer = null; openEvents(); }, wait);
  }
  function checkLink(soon) {
    if (Date.now() - lastSeen > (soon ? 20000 : DEAD_MS)) { linkDown(); heartbeat(); openEvents(); }
  }
  setInterval(() => checkLink(false), 3000);
  // WebKit can drop the stream while a confirm()/alert()/prompt() is open: check it right after one
  ["confirm", "alert", "prompt"].forEach((k) => {
    const f = window[k];
    if (typeof f !== "function") return;
    window[k] = function (...a) {
      const r = f.apply(window, a);
      setTimeout(() => { heartbeat(); if (!es || es.readyState !== 1) openEvents(); }, 0);
      return r;
    };
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    heartbeat(); checkLink(true); resumeAudio();
    if (micOn) checkCapture();
  });
  window.addEventListener("pageshow", (e) => { if (e.persisted) { heartbeat(); checkLink(true); } });
  window.addEventListener("online", () => { heartbeat(); checkLink(true); });
  window.addEventListener("offline", () => { linkDown(); });
  window.__phoneLink = () => ({ cid: CID, lastId, state: es && es.readyState, up: !downSince, opens, clips: clipsPlayed,
    mic: micOn, capture: capStage, ctx: ctx && ctx.state, sent: micSent, kept: micKept, held: hold, inbox: inbox.length, audio: audioOn() });

  // ------------------------------------------------------------ spoken replies: short clips by URL
  let ctx = null, out = null, nextT = 0, sources = [], gen = 0, chain = Promise.resolve(), clipsPlayed = 0;
  const audioOn = () => localStorage.getItem("cva-audio") !== "off";
  function setAudio(on, quiet) {
    localStorage.setItem("cva-audio", on ? "on" : "off");
    renderAudioBtn();
    if (!on) stopAudio(); else unlockAudio();
    post("/audio", { on }).catch(() => {});
    if (!quiet) toast(on ? "Spoken replies play on this phone." : "Text only here (speech plays on the Mac).", "Speaker");
  }
  function renderAudioBtn() {
    const b = $("phone-audio");
    if (!b) return;
    b.hidden = false; b.textContent = audioOn() ? "🔊" : "🔇";
    b.setAttribute("aria-pressed", String(audioOn()));
    b.title = audioOn() ? "Spoken replies play on this phone (tap for text only)" : "Text only here (tap to hear replies on this phone)";
  }
  function audioContext() {
    if (!ctx) {
      ctx = new (window.AudioContext || window.webkitAudioContext)();
      out = ctx.createGain(); out.gain.value = MUTE ? 0 : 1; out.connect(ctx.destination);
    }
    return ctx;
  }
  function setSession(type) { try { if (navigator.audioSession) navigator.audioSession.type = type; } catch (e) {} }
  function unlockAudio() {   // needs a tap (autoplay rules); iOS: play even with the ring/silent switch on
    if (!micOn) setSession("playback");
    audioContext(); resumeAudio();
  }
  function resumeAudio() { if (ctx && ctx.state !== "running") ctx.resume().catch(() => {}); }
  ["pointerdown", "touchend", "keydown"].forEach((t) => window.addEventListener(t, unlockAudio, { capture: true, passive: true }));
  function stopAudio() { gen++; sources.forEach((s) => { try { s.stop(); } catch (e) {} }); sources = []; nextT = 0; chain = Promise.resolve(); }
  function playing() { return !!ctx && (sources.length > 0 || nextT > ctx.currentTime - 0.4); }
  function playClip(ev) {
    if (!audioOn() || !ctx || Date.now() / 1000 - (ev.t || 0) > 30) return;   // stale speech after a long drop: skip
    const g = gen;
    const buf = fetchT(ev.url, {}, 30000).then((r) => r.ok ? r.arrayBuffer() : null)
      .then((ab) => ab && new Promise((res) => ctx.decodeAudioData(ab, res, () => res(null)))).catch(() => null);
    chain = chain.then(() => buf).then((b) => {      // fetched in parallel, played in order
      if (!b || g !== gen) return;
      clipsPlayed++;
      const s = ctx.createBufferSource(); s.buffer = b; s.connect(out);
      if (nextT < ctx.currentTime + 0.05) nextT = ctx.currentTime + 0.1;
      s.start(nextT); nextT += b.duration; sources.push(s);
      s.onended = () => { sources = sources.filter((x) => x !== s); };
    });
  }

  // ------------------------------------------------------------ hands-free voice chat on the phone
  let micOn = false, stream = null, srcNode = null, node = null, sink = null;
  let pending = [], pendingLen = 0, queued = 0, sendChain = Promise.resolve(), lastKeep = 0, micSent = 0, micKept = 0;
  const OUT_SR = 16000, SEND_EVERY = 3200;   // 200 ms per POST
  const MAX_QUEUED = 10;                     // 2 s waiting on a stuck link: older speech is useless, drop new
  function downsample(input, inRate) {
    if (inRate === OUT_SR) return Float32Array.from(input);
    const ratio = inRate / OUT_SR, n = Math.floor(input.length / ratio), o = new Float32Array(n);
    for (let i = 0; i < n; i++) {   // average the input samples that fall into each output sample
      const a = Math.floor(i * ratio), b = Math.min(input.length, Math.floor((i + 1) * ratio));
      let s = 0; for (let j = a; j < b; j++) s += input[j];
      o[i] = s / Math.max(1, b - a);
    }
    return o;
  }
  function upload(body) {
    if (queued >= MAX_QUEUED) return;
    queued++;
    sendChain = sendChain.then(() => fetchT("/audio/in?fmt=i16", { method: "POST",
      headers: { "Content-Type": "application/octet-stream", ...HDR }, body }, 8000))
      .then((r) => { if (r.status === 409 && micOn) { stopCapture(); toast("Voice chat ended on the Mac.", "Voice chat"); } })
      .catch(() => {}).finally(() => { queued--; });
  }
  function onMic(samples, rate) {
    if (!micOn) return;
    const d = downsample(samples, rate);
    let sq = 0; for (let i = 0; i < d.length; i++) sq += d[i] * d[i];
    engine({ type: "level", value: Math.min(1, Math.sqrt(sq / (d.length || 1)) * 8) });
    pending.push(d); pendingLen += d.length;
    if (pendingLen < SEND_EVERY) return;
    const all = new Float32Array(pendingLen); let o = 0;
    pending.forEach((p) => { all.set(p, o); o += p.length; });
    pending = []; pendingLen = 0;
    if (playing()) {   // a reply is playing on this phone: don't send it back as speech (no echo turns)
      if (Date.now() - lastKeep > 1000) { lastKeep = Date.now(); micKept++; upload(new ArrayBuffer(0)); }
      return;
    }
    const i16 = new Int16Array(all.length);
    for (let i = 0; i < all.length; i++) i16[i] = Math.max(-32768, Math.min(32767, Math.round(all[i] * 32767)));
    micSent++;
    upload(i16.buffer);
  }
  const WORKLET = "registerProcessor('cva-mic', class extends AudioWorkletProcessor {" +
    "process(inputs) { const c = inputs[0] && inputs[0][0]; if (c) this.port.postMessage(c.slice(0)); return true; } });";
  let capStage = "";
  async function startCapture() {
    const c = audioContext();
    setSession("play-and-record");
    capStage = "asking";
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    capStage = "granted";
    resumeAudio();
    srcNode = c.createMediaStreamSource(stream);
    capStage = "source";
    try {
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
      await c.audioWorklet.addModule(url);
      capStage = "worklet";
      node = new AudioWorkletNode(c, "cva-mic");
      node.port.onmessage = (m) => onMic(m.data, c.sampleRate);
    } catch (e) {   // older browsers
      node = c.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = (e2) => onMic(e2.inputBuffer.getChannelData(0), c.sampleRate);
    }
    srcNode.connect(node);
    sink = c.createGain(); sink.gain.value = 0;   // keeps the graph pulling, plays nothing
    node.connect(sink); sink.connect(c.destination);
    capStage = "capturing";
  }
  function stopCapture() {
    micOn = false;
    try { srcNode && srcNode.disconnect(); node && node.disconnect(); sink && sink.disconnect(); } catch (e) {}
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = node = srcNode = sink = null; pending = []; pendingLen = 0;
    setSession("playback");
    engine({ type: "level", value: 0 });
    if (ui()) { ui().listening = false; if (window.renderState) window.renderState(); }
  }
  async function checkCapture() {   // back from the background: iOS may have ended the mic track
    if (!micOn || !stream) return;
    if (stream.getTracks().some((t) => t.readyState === "live")) return;
    try { stopCaptureOnly(); await startCapture(); post("/mic", { on: true }).catch(() => {}); }
    catch (e) { stopCapture(); toast("The microphone stopped: " + e.message, "Voice chat"); }
  }
  function stopCaptureOnly() {
    try { srcNode && srcNode.disconnect(); node && node.disconnect(); sink && sink.disconnect(); } catch (e) {}
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = node = srcNode = sink = null;
  }
  async function setPhoneMic(on) {
    if (on && !micOn) {
      if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        toast("Phones only allow the microphone on a secure (https) address. On the Mac: Settings > Phone > " +
              "Set up secure address, then open the https link on this phone.", "Voice chat");
        return false;
      }
      try { await startCapture(); }
      catch (e) {
        capStage = "failed: " + ((e && e.message) || e);
        stopCaptureOnly(); setSession("playback"); toast("Microphone not available: " + ((e && e.message) || e), "Voice chat");
        return false;
      }
      micOn = true;
      let r = null;
      try { r = await (await post("/mic", { on: true })).json(); } catch (e) {}
      if (!r || !r.on) {
        stopCapture();
        toast(r ? "The Mac couldn't start voice chat (speech recognition not loaded yet?)." : "Can't reach the Mac.", "Voice chat");
        return false;
      }
      if (!audioOn()) setAudio(true, true);   // voice chat: Claude answers out loud here
      return true;
    }
    if (!on && micOn) {
      stopCapture();
      post("/mic", { on: false }).catch(() => {});
    }
    return micOn;
  }
  // a page that goes away ends its voice chat at once (the Mac also notices a vanished phone by itself)
  window.addEventListener("pagehide", () => {
    if (micOn) fetch("/mic", { method: "POST", keepalive: true, credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...HDR }, body: '{"on":false}' }).catch(() => {});
  });

  // ------------------------------------------------------------ layout bits the shared UI needs on a phone
  function fit() {   // keep the composer above the on-screen keyboard
    const vv = window.visualViewport, app = $("app");
    if (!vv || !app) return;
    app.style.height = vv.height + "px";
    app.style.transform = vv.offsetTop ? `translateY(${vv.offsetTop}px)` : "";
  }
  window.addEventListener("DOMContentLoaded", () => {
    const b = $("phone-audio");
    if (b) { b.onclick = () => setAudio(!audioOn()); renderAudioBtn(); }
    if (window.visualViewport) {
      visualViewport.addEventListener("resize", fit); visualViewport.addEventListener("scroll", fit); fit();
    }
    window.addEventListener("orientationchange", () => setTimeout(fit, 300));
    openEvents();
    heartbeat();
    window.dispatchEvent(new Event("pywebviewready"));
  });
  // an old (1.7.0) service worker removes itself (/sw.js answers with one that unregisters)
  if (navigator.serviceWorker && navigator.serviceWorker.getRegistrations) {
    navigator.serviceWorker.getRegistrations().then((rs) => rs.forEach((r) => r.unregister())).catch(() => {});
  }
})();
