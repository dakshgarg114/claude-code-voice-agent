// Item 15: phone bridge. Loaded only when app/web_server.py serves the page to a phone browser.
// It stands in for pywebview: window.pywebview.api.<name>(...) becomes POST /rpc, engine events
// arrive over Server-Sent Events (/events), the mic button streams the PHONE's microphone to the Mac
// (/audio/in, int16 16 kHz), and Claude's voice plays on the phone (/audio/out, 8-bit mu-law 24 kHz).
(function () {
  "use strict";
  window.__PHONE = true;
  let micOn = false;
  // This page's id: the server replaces an older stream from the same page at once and drops the
  // streams of a page that stopped sending heartbeats (a phone that vanished without closing them).
  const CID = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  const HB_MS = 10000;
  const HDR = { "X-CVA-Client": CID };
  function heartbeat() {
    fetch("/alive", { method: "POST", credentials: "same-origin", headers: HDR, keepalive: true }).catch(() => {});
  }
  setInterval(heartbeat, HB_MS);

  function fetchT(url, opts, ms) {   // fetch with a time limit (a request on a dead link never ends)
    const ac = new AbortController(), t = setTimeout(() => ac.abort(), ms);
    return fetch(url, { ...opts, signal: ac.signal }).finally(() => clearTimeout(t));
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let rpcSeq = 0;
  // A call that fails on the network (or times out) is sent again with the same request id; the
  // server answers a repeat from the first try, so nothing runs twice (e.g. a message sent twice).
  async function call(method, args) {
    if (method === "set_listening") return setPhoneMic(!!args[0]);
    const body = JSON.stringify({ method, args, rid: CID + "-" + (++rpcSeq) });
    const ms = 30000 + body.length / 20;   // big uploads (images) get more time on a slow link
    let err = null;
    for (let attempt = 0; attempt < 4; attempt++) {
      if (attempt) await sleep(600 * 2 ** (attempt - 1));
      let r;
      try {
        r = await fetchT("/rpc", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", ...HDR }, body }, ms);
      } catch (e) { err = e; continue; }
      const j = await r.json().catch(() => ({}));
      if (r.status === 502 || r.status === 503 || r.status === 504) { err = new Error(r.statusText); continue; }
      if (!r.ok) throw new Error(j.error || r.statusText);
      if (method === "get_state" && j.result) j.result.listening = micOn;
      return j.result;
    }
    throw new Error("Can't reach the Mac (" + ((err && err.message) || "network") + ")");
  }
  const api = new Proxy({}, { get: (_t, name) => (...args) => call(String(name), args) });
  window.pywebview = { api };

  function deliver(ev) {
    if (ev.type === "status") {   // the Mac reports ITS mic; on the phone it's the phone's mic that counts
      ev.listening = micOn;
      if (micOn && ev.state === "idle") ev.state = "listening";
    }
    if (ev.type === "level" && micOn) return;   // the phone shows its own mic level
    if (window.__engine) window.__engine(ev);
  }

  // ------------------------------------------------------------ the link to the Mac
  // Every event has an id; on a reconnect the server replays what this page missed (or says
  // "resync" and the page reloads the state). A watchdog reopens a stream that went quiet (the server
  // pings every 10 s): phones often lose a connection without either side noticing (screen locked,
  // Wi-Fi <-> cellular, Tailscale path change), and iOS gives up on an EventSource after an HTTP
  // error instead of retrying.
  const DEAD_MS = 25000;
  let banner = null, downSince = 0;
  function showBanner() {
    if (!downSince || Date.now() - downSince < 2500) return;
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "phone-link";
      banner.setAttribute("role", "status");
      banner.style.cssText = "position:fixed;top:calc(env(safe-area-inset-top,0px) + 6px);left:50%;transform:translateX(-50%);" +
        "z-index:9999;background:#333;color:#fff;font:13px -apple-system,system-ui,sans-serif;padding:6px 12px;" +
        "border-radius:14px;opacity:.92;pointer-events:none";
      banner.textContent = "Reconnecting to the Mac…";
      document.body.appendChild(banner);
    }
    banner.hidden = false;
  }
  function linkUp() { downSince = 0; if (banner) banner.hidden = true; }
  function linkDown() { if (!downSince) { downSince = Date.now(); setTimeout(showBanner, 2600); } }
  window.__phoneLink = () => ({ cid: CID, lastId, events: events && events.readyState, audio: audioOut && audioOut.readyState,
    up: !downSince, opens: opens });

  let events = null, lastId = "", lastSeen = Date.now(), backoff = 1000, retryTimer = null, opens = 0;
  function openEvents() {
    clearTimeout(retryTimer); retryTimer = null;
    if (events) events.close();
    opens++;
    const es = events = new EventSource("/events?cid=" + CID + (lastId ? "&last=" + encodeURIComponent(lastId) : ""));
    lastSeen = Date.now();
    const alive = () => { lastSeen = Date.now(); backoff = 1000; linkUp(); };
    es.onopen = alive;
    es.onmessage = (m) => {
      alive();
      if (m.lastEventId) lastId = m.lastEventId;
      try { deliver(JSON.parse(m.data)); } catch (e) { console.error(e); }
    };
    es.addEventListener("ping", alive);
    es.addEventListener("resync", () => { alive(); if (window.__resync) window.__resync(); });
    es.onerror = () => {
      if (es !== events) return;
      linkDown();
      if (es.readyState === 2) retryLater();     // CLOSED: the browser gave up; CONNECTING: it retries itself
    };
  }
  function retryLater() {
    if (retryTimer) return;
    const wait = backoff * (0.75 + Math.random() / 2);
    backoff = Math.min(backoff * 2, 15000);
    retryTimer = setTimeout(() => { retryTimer = null; openEvents(); if (audioOut) openAudio(); }, wait);
  }
  function checkLink(soon) {
    const quiet = Date.now() - lastSeen;
    if (quiet > (soon ? 12000 : DEAD_MS)) {
      linkDown();
      heartbeat();
      openEvents();
      if (audioOut) openAudio();
    } else if (audioOut && Date.now() - audioSeen > (soon ? 12000 : DEAD_MS)) {
      openAudio();
    }
  }
  setInterval(() => checkLink(false), 3000);
  // back from the background / a locked screen / bfcache, or the network came back: check right away
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    heartbeat(); checkLink(true);
    if (ctx && ctx.state !== "running") ctx.resume().catch(() => {});
  });
  window.addEventListener("pageshow", (e) => { if (e.persisted) { heartbeat(); checkLink(true); } });
  window.addEventListener("online", () => { heartbeat(); checkLink(true); });
  openEvents();

  // ------------------------------------------------------------ Claude's voice on the phone
  let ctx = null, nextTime = 0, sources = [], audioOut = null, audioSeen = Date.now();
  const JITTER = 0.15;
  function audioContext() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    // iOS leaves it "interrupted" after a call, Siri or the app going to the background
    if (ctx.state !== "running") ctx.resume().catch(() => {});
    return ctx;
  }
  function stopPlayback() {
    sources.forEach((s) => { try { s.stop(); } catch (e) {} });
    sources = []; nextTime = 0;
  }
  const ULAW = new Float32Array(256);   // 8-bit mu-law (mu = 255) -> float; see web_server.ulaw_encode
  for (let b = 0; b < 256; b++) { const y = b / 127.5 - 1; ULAW[b] = Math.sign(y) * (Math.pow(256, Math.abs(y)) - 1) / 255; }
  function playUlaw(b64) {
    const bin = atob(b64), n = bin.length;
    const c = audioContext(), buf = c.createBuffer(1, n, 24000), ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) ch[i] = ULAW[bin.charCodeAt(i)];
    schedule(c, buf);
  }
  function playPcm(b64) {   // int16 (older Mac app versions)
    const bin = atob(b64), n = bin.length >> 1;
    const c = audioContext(), buf = c.createBuffer(1, n, 24000), ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) {
      let v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8);
      if (v >= 32768) v -= 65536;
      ch[i] = v / 32768;
    }
    schedule(c, buf);
  }
  function schedule(c, buf) {
    const src = c.createBufferSource();
    src.buffer = buf; src.connect(c.destination);
    if (nextTime < c.currentTime + 0.02) nextTime = c.currentTime + JITTER;   // (re)start: jitter buffer
    src.start(nextTime);
    nextTime += buf.duration;
    sources.push(src);
    src.onended = () => { sources = sources.filter((s) => s !== src); };
  }
  function openAudio() {
    if (audioOut) audioOut.close();
    const es = audioOut = new EventSource("/audio/out?cid=" + CID);
    audioSeen = Date.now();
    const seen = () => { audioSeen = Date.now(); };
    es.onopen = seen;
    es.addEventListener("ping", seen);
    es.addEventListener("ulaw", (m) => { seen(); playUlaw(m.data); });
    es.addEventListener("pcm", (m) => { seen(); playPcm(m.data); });
    es.addEventListener("stop", () => { seen(); stopPlayback(); });
    es.addEventListener("end", seen);
    es.onerror = () => { if (es === audioOut && es.readyState === 2) retryLater(); };
  }
  function startSpeaker() {   // needs a user gesture first (browsers block autoplay)
    if (audioOut) { audioContext(); return; }
    audioContext();
    openAudio();
  }
  ["pointerdown", "keydown", "touchend"].forEach((t) =>
    window.addEventListener(t, startSpeaker, { capture: true, passive: true }));

  // ------------------------------------------------------------ the phone's microphone
  let stream = null, node = null, srcNode = null, pending = [], pendingLen = 0, sending = Promise.resolve();
  let queued = 0;
  const OUT_SR = 16000, SEND_EVERY = 3200;   // 200 ms per POST
  const MAX_QUEUED = 10;                     // 2 s of mic audio waiting: older speech is useless, drop new

  function downsample(input, inRate) {
    if (inRate === OUT_SR) return Float32Array.from(input);
    const ratio = inRate / OUT_SR, n = Math.floor(input.length / ratio), out = new Float32Array(n);
    for (let i = 0; i < n; i++) {   // average the input samples that fall into each output sample
      const a = Math.floor(i * ratio), b = Math.min(input.length, Math.floor((i + 1) * ratio));
      let s = 0; for (let j = a; j < b; j++) s += input[j];
      out[i] = s / Math.max(1, b - a);
    }
    return out;
  }
  function onMic(samples, rate) {
    const d = downsample(samples, rate);
    let sq = 0; for (let i = 0; i < d.length; i++) sq += d[i] * d[i];
    if (window.__engine) window.__engine({ type: "level", value: Math.min(1, Math.sqrt(sq / (d.length || 1)) * 8) });
    pending.push(d); pendingLen += d.length;
    if (pendingLen < SEND_EVERY) return;
    const out = new Float32Array(pendingLen); let o = 0;
    pending.forEach((p) => { out.set(p, o); o += p.length; });
    pending = []; pendingLen = 0;
    if (queued >= MAX_QUEUED) return;        // the link is stuck: don't pile up stale audio
    const i16 = new Int16Array(out.length);  // half the bytes of float32
    for (let i = 0; i < out.length; i++) i16[i] = Math.max(-32768, Math.min(32767, Math.round(out[i] * 32767)));
    queued++;
    sending = sending.then(() => fetchT("/audio/in?fmt=i16", {   // one at a time keeps the order
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream", ...HDR }, body: i16.buffer,
    }, 8000)).catch(() => {}).finally(() => { queued--; });
  }
  const WORKLET = "registerProcessor('va-mic', class extends AudioWorkletProcessor {" +
    "process(inputs) { const c = inputs[0] && inputs[0][0]; if (c) this.port.postMessage(c.slice(0)); return true; } });";

  async function setPhoneMic(on) {
    if (on && !micOn) {
      startSpeaker();
      const c = audioContext();
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        });
      } catch (e) {
        alert("Microphone not available: " + e.message + "\n(Phones only allow the mic over HTTPS.)");
        return false;
      }
      srcNode = c.createMediaStreamSource(stream);
      try {
        const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
        await c.audioWorklet.addModule(url);
        node = new AudioWorkletNode(c, "va-mic");
        node.port.onmessage = (m) => onMic(m.data, c.sampleRate);
      } catch (e) {   // older browsers
        node = c.createScriptProcessor(4096, 1, 1);
        node.onaudioprocess = (e2) => onMic(e2.inputBuffer.getChannelData(0), c.sampleRate);
      }
      srcNode.connect(node);
      const mute = c.createGain(); mute.gain.value = 0;   // keep the graph pulling, play nothing
      node.connect(mute); mute.connect(c.destination);
      micOn = true;
    } else if (!on && micOn) {
      micOn = false;
      try { srcNode && srcNode.disconnect(); node && node.disconnect(); } catch (e) {}
      if (stream) stream.getTracks().forEach((t) => t.stop());
      stream = node = srcNode = null; pending = []; pendingLen = 0;
      if (window.__engine) window.__engine({ type: "level", value: 0 });
    }
    return micOn;
  }

  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  window.addEventListener("DOMContentLoaded", () => window.dispatchEvent(new Event("pywebviewready")));
})();
