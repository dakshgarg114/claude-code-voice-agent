// 10.3: Settings > Models (speech recognition). window.renderModels(container) draws: the models on this Mac
// (active marked, size, Use, Delete), recommended models, a Hugging Face search limited to models CVA can run,
// downloads with progress + cancel, total disk used, and "Test models" (speed + agreement on your recordings).
(function () {
  const css = `
.mdl-sec { font-size: 12px; text-transform: uppercase; letter-spacing: .04em; color: var(--text-3); margin: 16px 0 6px; font-weight: 600; display: flex; align-items: center; gap: 8px; }
.mdl-sec:first-child { margin-top: 4px; }
.mdl-sec span { flex: 1; }
.mdl-sec small { text-transform: none; letter-spacing: 0; font-weight: 400; }
.mdl-card { border: 1px solid var(--border); background: var(--surface); border-radius: 12px; padding: 10px 12px; margin: 6px 0; display: flex; gap: 10px; align-items: center; }
.mdl-card.active { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent) inset; }
.mdl-main { flex: 1; min-width: 0; }
.mdl-name { font-weight: 600; font-size: 13.5px; color: var(--text); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mdl-repo { font: 11px ui-monospace, Menlo, monospace; color: var(--text-3); word-break: break-all; }
.mdl-note { font-size: 12px; color: var(--text-2); margin-top: 2px; }
.mdl-chips { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 5px; }
.mdl-chip { font-size: 11px; padding: 1px 7px; border-radius: 999px; background: var(--bg-2, rgba(127,127,127,.12)); color: var(--text-2); }
.mdl-chip.on { background: var(--accent-soft); color: var(--accent); font-weight: 500; }
.mdl-btns { display: flex; gap: 6px; flex-shrink: 0; align-items: center; }
.mdl-btns .btn { font-size: 12px; padding: 4px 10px; }
.mdl-btns .btn.primary, .mdl-bar .btn.primary { background: var(--accent); color: var(--accent-text); border-color: transparent; }
.mdl-btns .btn.danger { color: var(--danger); }
.mdl-prog { height: 4px; border-radius: 2px; background: var(--border); overflow: hidden; margin-top: 6px; }
.mdl-prog i { display: block; height: 100%; background: var(--accent); width: 0; transition: width .3s; }
.mdl-bar { display: flex; gap: 6px; align-items: center; margin: 6px 0; }
.mdl-bar input { flex: 1; border: 1px solid var(--border); border-radius: 9px; padding: 6px 10px; background: var(--surface); color: var(--text); font: inherit; font-size: 13px; }
.mdl-msg { font-size: 12px; color: var(--text-3); margin: 4px 2px; min-height: 15px; }
.mdl-msg.err { color: var(--danger); }
.mdl-test { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 6px; }
.mdl-test th, .mdl-test td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
.mdl-test th { color: var(--text-3); font-weight: 600; }
.mdl-outs { font-size: 11.5px; color: var(--text-2); }
.mdl-outs div { margin: 2px 0; }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const M = window.MODELS = { data: null, results: null, query: "", msg: "", err: false, container: null, busy: false, showOuts: false };
  const api = () => window.pywebview && window.pywebview.api;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const size = (b) => !b ? "?" : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`;
  const say = (m, err) => { M.msg = m || ""; M.err = !!err; };

  function chips(m) {
    const c = [];
    if (m.speed) c.push(m.speed);
    if (m.languages) c.push(m.languages);
    if (m.custom_words) c.push(`Custom words: ${m.custom_words}`);
    return `<div class="mdl-chips">${c.map((x) => `<span class="mdl-chip">${esc(x)}</span>`).join("")}</div>`;
  }

  function dlState(repo) { return ((M.data && M.data.downloads) || {})[repo]; }

  function card(m, where) {
    const d = M.data, dl = dlState(m.repo), active = m.repo === d.active;
    const installed = m.installed || (d.installed || []).some((x) => x.repo === m.repo);
    let btns = "";
    if (dl && dl.status === "downloading") {
      btns = `<button class="btn" data-mdl-cancel="${esc(m.repo)}">Cancel</button>`;
    } else if (active) {
      btns = `<span class="mdl-chip on">${d.switching ? "Loading…" : "In use"}</span>`;
    } else if (installed) {
      const only = (d.installed || []).length <= 1;
      btns = `<button class="btn primary" data-mdl-use="${esc(m.repo)}" ${d.switching ? "disabled" : ""}>Use</button>` +
        (where === "installed" ? `<button class="btn danger" data-mdl-del="${esc(m.repo)}" ${only ? "disabled title=\"It's the only one\"" : ""}>Delete</button>` : "");
    } else {
      btns = `<button class="btn" data-mdl-get="${esc(m.repo)}">Download${m.size ? " · " + size(m.size) : ""}</button>`;
    }
    let prog = "";
    if (dl && dl.status === "downloading") {
      const pct = dl.total ? Math.min(100, Math.round(100 * dl.done / dl.total)) : 0;
      prog = `<div class="mdl-prog"><i style="width:${pct}%"></i></div><div class="mdl-repo">${size(dl.done)}${dl.total ? " of " + size(dl.total) : ""}</div>`;
    } else if (dl && dl.status === "error") {
      prog = `<div class="mdl-msg err">${esc(dl.error || "The download didn't finish. Press Download to retry.")}</div>`;
    }
    const sz = where === "installed" ? `<span class="mdl-chip">${size(m.size)}</span>` : "";
    return `<div class="mdl-card${active ? " active" : ""}" data-repo="${esc(m.repo)}"><div class="mdl-main">
      <div class="mdl-name">${esc(m.name)}${active ? '<span class="mdl-chip on">Active</span>' : ""}${sz}</div>
      <div class="mdl-repo">${esc(m.repo)}</div>${m.note ? `<div class="mdl-note">${esc(m.note)}</div>` : ""}${chips(m)}${prog}
    </div><div class="mdl-btns">${btns}</div></div>`;
  }

  function testHtml() {
    const t = M.data.test;
    let out = `<div class="mdl-sec"><span>Speech quality check</span><button class="btn" id="mdl-test" ${t && t.running ? "disabled" : ""}>${t && t.running ? "Testing…" : "Test models"}</button></div>
      <div class="mdl-msg">Runs every installed model on your recent recordings (on this Mac, nothing is sent anywhere), or on the built-in test audio if there are none.${t && t.status ? " " + esc(t.status) : ""}</div>`;
    const r = t && t.result;
    if (!r) return out;
    out += `<div class="mdl-msg">${r.samples.length} clips from ${esc(r.source)}, ${r.audio_s} s of audio.${r.has_refs ? " Agreement = how closely the words match what was sent for each recording." : ""}</div>`;
    out += `<table class="mdl-test"><tr><th>Model</th><th>Speed</th>${r.has_refs ? "<th>Agreement</th>" : ""}<th>Load</th></tr>` +
      r.models.map((m) => `<tr><td>${esc(m.name)}</td><td>${m.error ? `<span style="color:var(--danger)">${esc(m.error)}</span>` : m.speed ? m.speed + "× real time" : "?"}</td>${r.has_refs ? `<td>${m.agreement != null ? m.agreement + "%" : "–"}</td>` : ""}<td>${m.load_s != null ? m.load_s + " s" : ""}</td></tr>`).join("") + "</table>";
    out += `<div class="mdl-bar"><button class="btn" id="mdl-outs">${M.showOuts ? "Hide" : "Show"} the outputs side by side</button></div>`;
    if (M.showOuts) {
      out += `<table class="mdl-test"><tr><th>Clip</th>${r.models.map((m) => `<th>${esc(m.name)}</th>`).join("")}</tr>` +
        r.samples.map((s, i) => `<tr><td class="mdl-outs">${esc(s.name)}${s.ref ? `<div><i>sent: ${esc(s.ref)}</i></div>` : ""}</td>${r.models.map((m) => `<td class="mdl-outs">${esc((m.outputs || [])[i] || "")}</td>`).join("")}</tr>`).join("") + "</table>";
    }
    return out;
  }

  function draw() {
    const c = M.container, d = M.data;
    if (!c || !d) return;
    const instRepos = new Set((d.installed || []).map((m) => m.repo));
    const results = M.results ? (M.results.length ? M.results.map((m) => card({ ...m, installed: m.installed || instRepos.has(m.repo) }, "search")).join("")
      : `<div class="mdl-msg">No models CVA can run match that.</div>`) : "";
    c.innerHTML = `
      <div class="mdl-sec"><span>On this Mac</span><small id="mdl-disk">${size(d.disk)} used</small></div>
      ${(d.installed || []).map((m) => card(m, "installed")).join("") || '<div class="mdl-msg">No speech models yet. Download one below.</div>'}
      <div class="mdl-msg">Only one speech model is in memory at a time; switching unloads the old one. Unused models still unload after the idle time in Advanced.</div>
      <div class="mdl-sec"><span>Recommended</span></div>
      ${d.recommended.filter((m) => !m.installed).map((m) => card(m, "rec")).join("") || '<div class="mdl-msg">All recommended models are installed.</div>'}
      <div class="mdl-sec"><span>Search Hugging Face</span><small>Only models CVA can run (mlx-community Parakeet and Whisper)</small></div>
      <div class="mdl-bar"><input id="mdl-q" placeholder="e.g. whisper large, parakeet v3" value="${esc(M.query)}"><button class="btn" id="mdl-go" ${M.busy ? "disabled" : ""}>${M.busy ? "Searching…" : "Search"}</button></div>
      <div class="mdl-msg${M.err ? " err" : ""}" id="mdl-msg">${esc(M.msg)}</div>
      <div id="mdl-results">${results}</div>
      ${testHtml()}`;
    wire(c);
  }

  async function act(p, okMsg) {
    const r = await p;
    if (r && r.ok === false) say(r.error || "That didn't work.", true); else if (okMsg) say(okMsg(r));
    await load();
    draw();
  }

  function wire(c) {
    const q = c.querySelector("#mdl-q");
    const go = async () => {
      M.query = q.value.trim(); M.busy = true; say(""); draw();
      const r = await api().stt_search(M.query);
      M.busy = false;
      if (r && r.ok) { M.results = r.results; say(`${r.results.length} model${r.results.length === 1 ? "" : "s"} CVA can run.`); }
      else { M.results = null; say((r && r.error) || "Search failed.", true); }
      draw();
    };
    c.querySelector("#mdl-go").onclick = go;
    q.onkeydown = (e) => { if (e.key === "Enter") go(); };
    q.oninput = () => { M.query = q.value; };
    c.querySelectorAll("[data-mdl-use]").forEach((b) => b.onclick = () => act(api().stt_use(b.dataset.mdlUse), () => "Switching… the new model loads in a few seconds."));
    c.querySelectorAll("[data-mdl-get]").forEach((b) => b.onclick = () => act(api().stt_download(b.dataset.mdlGet), () => ""));
    c.querySelectorAll("[data-mdl-cancel]").forEach((b) => b.onclick = () => act(api().stt_cancel(b.dataset.mdlCancel), () => "Download cancelled."));
    c.querySelectorAll("[data-mdl-del]").forEach((b) => b.onclick = () => {
      const repo = b.dataset.mdlDel;
      if (!window.confirm(`Delete ${repo} from this Mac?`)) return;
      act(api().stt_delete(repo), (r) => `Deleted. ${size(r.freed)} freed.`);
    });
    const t = c.querySelector("#mdl-test");
    if (t) t.onclick = () => act(api().stt_test(), () => "");
    const o = c.querySelector("#mdl-outs");
    if (o) o.onclick = () => { M.showOuts = !M.showOuts; draw(); };
  }

  async function load() {
    if (!api() || !api().stt_models) return;
    M.data = await api().stt_models();
  }

  let pending = null;
  window.renderModels = async function (container) {
    if (container) M.container = container;
    if (window.__PHONE) { M.container.innerHTML = '<div class="mdl-msg">Speech models are managed on the Mac (Settings > Models).</div>'; return; }
    if (pending) return;
    pending = (async () => {
      await load();
      const q = M.container && M.container.querySelector("#mdl-q");
      const typing = q && document.activeElement === q;
      if (typing) { M.query = q.value; }
      draw();
      if (typing) { const n = M.container.querySelector("#mdl-q"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }
    })();
    try { await pending; } finally { pending = null; }
  };
})();
