// Agents panel (items 9/11, R3). window.renderAgents(container, tree) draws the live tree of helper
// agents from the engine's flat "agents" list (id, name, parent, depth, status, activity, ...):
// connector lines between parent and children, collapsible parents (child count when collapsed), and
// a status colour with a text label on every card. Clicking a card opens the agent view
// (window.openAgentView, R4) when it exists.
(function () {
  const css = `
.ag-wrap { font-size: 13px; color: var(--text-2); --ag-green: #2f9e5b; --ag-yellow: #c9961a; --ag-red: var(--danger, #d0453a); --ag-blue: #3b7dd8; }
.ag-empty { color: var(--text-3); padding: 8px 2px; font-size: 12.5px; }
.ag-legend { display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 11px; color: var(--text-3); margin: 2px 0 8px; }
.ag-legend span { display: inline-flex; align-items: center; gap: 4px; }
.ag-tree, .ag-tree ul { list-style: none; margin: 0; padding: 0; }
.ag-tree ul { margin-left: 11px; padding-left: 14px; border-left: 1.5px solid var(--border); }
.ag-tree ul > li { position: relative; }
.ag-tree ul > li::before { content: ""; position: absolute; left: -14px; top: 19px; width: 12px; border-top: 1.5px solid var(--border); }
.ag-tree ul > li:last-child::after { content: ""; position: absolute; left: -16px; top: 20px; bottom: 0; width: 3px; background: var(--bg, var(--surface)); }
.ag-tree li.collapsed > ul { display: none; }
.ag-card { display: flex; align-items: center; gap: 7px; padding: 6px 8px; margin: 4px 0; border: 1px solid var(--border);
  background: var(--surface); border-radius: 10px; cursor: pointer; min-width: 0; }
.ag-card:hover { border-color: var(--text-3); }
.ag-card.root { cursor: default; font-weight: 600; background: transparent; border-style: dashed; }
.ag-main { flex: 1; min-width: 0; }
.ag-line1 { display: flex; align-items: center; gap: 6px; min-width: 0; }
.ag-name { font-weight: 600; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ag-type { font-size: 10.5px; color: var(--text-3); border: 1px solid var(--border); border-radius: 5px; padding: 0 4px; white-space: nowrap; }
.ag-status { font-size: 11px; font-weight: 600; white-space: nowrap; margin-left: auto; }
.ag-act { color: var(--text-3); font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-top: 1px; }
.ag-dot { width: 9px; height: 9px; border-radius: 50%; flex: none; background: var(--text-3); }
.ag-dot.running { background: var(--ag-green); animation: ag-pulse 1.2s ease-in-out infinite; }
.ag-dot.done, .ag-dot.idle { background: var(--ag-yellow); }
.ag-dot.error { background: var(--ag-red); }
.ag-dot.waiting_approval { background: var(--ag-blue); }
.ag-dot.stopped { background: var(--text-3); }
.ag-status.running { color: var(--ag-green); } .ag-status.done, .ag-status.idle { color: var(--ag-yellow); }
.ag-status.error { color: var(--ag-red); } .ag-status.waiting_approval { color: var(--ag-blue); }
.ag-status.stopped { color: var(--text-3); }
.ag-dot.interrupted { background: transparent; border: 2px solid var(--text-3); }
.ag-status.interrupted { color: var(--text-3); }
.ag-dot.paused { background: repeating-linear-gradient(45deg, var(--text-3) 0 2px, transparent 2px 4px); border: 1px solid var(--text-3); }
.ag-status.paused { color: var(--text-3); font-style: italic; }
.ag-card.paused { background: repeating-linear-gradient(135deg, var(--surface) 0 8px, var(--surface-2, #eee) 8px 16px); }
@keyframes ag-pulse { 0%, 100% { box-shadow: 0 0 0 0 rgba(47,158,91,.55); } 50% { box-shadow: 0 0 0 4px rgba(47,158,91,0); opacity: .6; } }
.ag-caret { border: 0; background: transparent; color: var(--text-3); width: 16px; padding: 0; cursor: pointer; font-size: 11px; flex: none; }
.ag-caret.none { visibility: hidden; }
.ag-count { font-size: 10.5px; color: var(--text-3); background: var(--surface-2, var(--border)); border-radius: 99px; padding: 0 6px; white-space: nowrap; }
.ag-stop { border: 1px solid var(--border); background: transparent; color: var(--ag-red); border-radius: 6px;
  font-size: 11px; padding: 2px 7px; cursor: pointer; flex: none; }
.ag-stop:hover { background: var(--accent-soft); }
.ag-act-btn { border: 1px solid var(--border); background: transparent; color: var(--text-3); border-radius: 6px; font-size: 11px; padding: 2px 7px; cursor: pointer; flex: none; }
.ag-act-btn:hover { color: var(--text-2); border-color: var(--text-3); }
.ag-act-btn.danger { color: var(--ag-red); }
.ag-bar { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; }
.ag-filter { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.ag-filter button { border: 0; background: transparent; color: var(--text-3); font-size: 12px; padding: 4px 9px; cursor: pointer; }
.ag-filter button.on { background: var(--accent-soft); color: var(--accent); font-weight: 500; }
.ag-card.archived { opacity: .85; }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const collapsed = new Set();
  const LABEL = { waiting_approval: "needs approval", running: "working", idle: "waiting for helpers",
                  done: "done", error: "failed", stopped: "stopped", interrupted: "interrupted",
                  paused: "paused: limit" };
  const LIVE = ["waiting_approval", "running", "idle", "paused", "interrupted"];
  const FINISHED = ["done", "error", "stopped"];
  // 8.3: "active" shows helpers not archived; "archived" the ones the user archived (still openable)
  window.AG_FILTER = window.AG_FILTER || "active";
  window.agentsShown = (tree) => (tree || []).filter((a) => window.AG_FILTER === "archived" ? !!a.archived_at : !a.archived_at);
  const agApi = () => window.pywebview && window.pywebview.api;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  window.AGENT_LABEL = LABEL;

  function childrenMap(tree) {
    const ids = new Set(tree.map((a) => a.id));
    const kids = {};
    for (const a of tree) {
      const p = ids.has(a.parent) ? a.parent : "__top";
      (kids[p] = kids[p] || []).push(a);
    }
    for (const k in kids) kids[k].sort((x, y) => x.created - y.created);
    return kids;
  }

  function countAll(kids, id) {
    return (kids[id] || []).reduce((n, c) => n + 1 + countAll(kids, c.id), 0);
  }

  function card(a, kids) {
    const li = document.createElement("li");
    li.dataset.id = a.id;
    const n = countAll(kids, a.id);
    if (n && collapsed.has(a.id)) li.classList.add("collapsed");
    const live = LIVE.includes(a.status);
    li.innerHTML = `
      <div class="ag-card ${a.status === "paused" ? "paused" : ""}" title="Open ${esc(a.name)}">
        <button class="ag-caret ${n ? "" : "none"}" title="Collapse / expand">${collapsed.has(a.id) ? "▸" : "▾"}</button>
        <span class="ag-dot ${esc(a.status)}"></span>
        <div class="ag-main">
          <div class="ag-line1">
            <span class="ag-name">${esc(a.name)}</span>
            ${a.agent_type ? `<span class="ag-type">${esc(a.agent_type)}</span>` : ""}
            ${a.model ? `<span class="ag-type ag-model" title="Model">${esc(a.model)}</span>` : ""}
            ${n && collapsed.has(a.id) ? `<span class="ag-count">${n} helper${n > 1 ? "s" : ""}</span>` : ""}
            <span class="ag-status ${esc(a.status)}">${esc(LABEL[a.status] || a.status)}</span>
          </div>
          <div class="ag-act">${esc(a.activity || "")}</div>
        </div>
        ${live ? `<button class="ag-stop" title="Stop this agent and its helpers">Stop</button>` : ""}
        ${!live && FINISHED.includes(a.status) && !a.archived_at ? `<button class="ag-act-btn" data-arch="1" title="Move to Archived (with its helpers)">Archive</button>` : ""}
        ${a.archived_at ? `<button class="ag-act-btn" data-arch="0" title="Back to the active list">Unarchive</button><button class="ag-act-btn danger" data-del title="Delete for good">Delete</button>` : ""}
      </div>`;
    if (a.archived_at) li.querySelector(".ag-card").classList.add("archived");
    const c = li.querySelector(".ag-card");
    c.onclick = (e) => {
      if (e.target.closest(".ag-stop")) {
        e.target.disabled = true;
        window.pywebview && window.pywebview.api.stop_agent(a.id);
        return;
      }
      const arch = e.target.closest("[data-arch]");
      if (arch) {
        arch.disabled = true;
        Promise.resolve(agApi() && agApi().archive_agent(a.id, arch.dataset.arch === "1")).then((r) => {
          if (r && !r.ok && window.toast) window.toast({ title: "Archive", text: r.error, failed: true });
        });
        return;
      }
      if (e.target.closest("[data-del]")) {
        const n = countAll(kids, a.id);
        if (!confirm(`Delete ${a.name}${n ? ` and its ${n} helper${n > 1 ? "s" : ""}` : ""} for good? Its transcript and result are removed.`)) return;
        Promise.resolve(agApi() && agApi().delete_agent(a.id)).then((r) => {
          if (r && !r.ok && window.toast) window.toast({ title: "Delete", text: r.error, failed: true });
        });
        return;
      }
      if (e.target.closest(".ag-caret")) {
        if (collapsed.has(a.id)) collapsed.delete(a.id); else collapsed.add(a.id);
        window.renderAgents(window.__agContainer, window.AGENTS || []);
        return;
      }
      if (window.openAgentView) window.openAgentView(a.id);
    };
    if (kids[a.id]) {
      const ul = document.createElement("ul");
      kids[a.id].forEach((k) => ul.appendChild(card(k, kids)));
      li.appendChild(ul);
    }
    return li;
  }

  window.renderAgents = function (container, tree) {
    if (!container) return;
    window.__agContainer = container;
    const all = tree || [];
    const nArch = all.filter((a) => a.archived_at).length;
    if (!nArch && window.AG_FILTER === "archived") window.AG_FILTER = "active";
    tree = window.agentsShown(all);
    const wrap = document.createElement("div");
    wrap.className = "ag-wrap";
    const nFinished = all.filter((a) => !a.archived_at && FINISHED.includes(a.status)).length;
    const bar = `<div class="ag-bar">${nArch ? `<span class="ag-filter"><button data-filter="active" class="${window.AG_FILTER === "active" ? "on" : ""}">Active</button><button data-filter="archived" class="${window.AG_FILTER === "archived" ? "on" : ""}">Archived (${nArch})</button></span>` : ""}
      <span style="flex:1"></span>${window.AG_FILTER === "active" && nFinished ? `<button class="ag-fullbtn" data-archall title="Archive every finished, failed or stopped helper tree">Archive all finished</button>` : ""}
      ${tree.length ? `<button class="ag-fullbtn" data-full>⤢ Full tree</button>` : ""}</div>`;
    const hook = () => {
      wrap.querySelectorAll("[data-filter]").forEach((b) => b.onclick = () => { window.AG_FILTER = b.dataset.filter; window.renderAgents(container, window.AGENTS || []); });
      const aa = wrap.querySelector("[data-archall]");
      if (aa) aa.onclick = () => { aa.disabled = true; agApi() && agApi().archive_finished_agents(); };
      const full = wrap.querySelector("[data-full]");
      if (full) full.onclick = () => window.openFullTree && window.openFullTree();
    };
    if (!tree.length) {
      wrap.innerHTML = bar + `<div class="ag-empty">${window.AG_FILTER === "archived" ? "No archived helpers." : nArch ? "No active helpers. Archived ones are under Archived." : "No helper agents. Ask Claude to hand a long task to a helper."}</div>`;
      hook();
      container.replaceChildren(wrap);
      return;
    }
    wrap.innerHTML = bar + `<div class="ag-legend">
        <span><i class="ag-dot running"></i>working</span><span><i class="ag-dot done"></i>done / idle</span>
        <span><i class="ag-dot error"></i>failed</span><span><i class="ag-dot waiting_approval"></i>needs approval</span>
        <span><i class="ag-dot paused"></i>paused: limit</span></div>`;
    hook();
    const kids = childrenMap(tree);
    const root = document.createElement("ul");
    root.className = "ag-tree";
    const rli = document.createElement("li");
    const live = tree.filter((a) => LIVE.includes(a.status)).length;
    rli.innerHTML = `<div class="ag-card root"><span class="ag-dot done"></span><div class="ag-main"><div class="ag-line1">
        <span class="ag-name">orchestrator</span><span class="ag-status" style="color:var(--text-3)">${live} active</span></div></div></div>`;
    const ul = document.createElement("ul");
    (kids.__top || []).forEach((a) => ul.appendChild(card(a, kids)));
    rli.appendChild(ul);
    root.appendChild(rli);
    wrap.appendChild(root);
    container.replaceChildren(wrap);
  };
})();

// R4: full-screen agent view. window.openAgentView(id) shows the agent's transcript over the app:
// the task first (from its parent), live activity (assistant text, one-line tool calls that expand,
// helper spawns), direct messages with the user, and the result, clearly marked. The input at the
// bottom (and the mic, while the view is open) talks to this agent directly. Esc or X closes it.
(function () {
  const css = `
.av-overlay { position: fixed; inset: 0; z-index: 1000; background: var(--bg, #F7F6F2); display: flex; flex-direction: column; }
.av-head { display: flex; align-items: center; gap: 10px; padding: 12px 18px; border-bottom: 1px solid var(--border); background: var(--surface); }
.av-title { display: flex; flex-direction: column; min-width: 0; flex: 1; }
.av-title b { font-size: 15px; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.av-sub { font-size: 12px; color: var(--text-3); }
.av-close { border: 1px solid var(--border); background: transparent; border-radius: 8px; width: 30px; height: 30px; cursor: pointer; color: var(--text-2); font-size: 16px; }
.av-body { flex: 1; overflow: auto; padding: 18px 0 24px; }
.av-col { max-width: 760px; margin: 0 auto; padding: 0 18px; display: flex; flex-direction: column; gap: 8px; }
.av-from { font-size: 11px; color: var(--text-3); margin: 0 4px 2px; }
.av-bub { padding: 9px 12px; border-radius: 14px; white-space: pre-wrap; word-break: break-word; font-size: 13.5px; line-height: 1.45; max-width: 88%; }
.av-left { align-self: flex-start; } .av-right { align-self: flex-end; text-align: right; }
.av-task .av-bub { background: var(--surface); border: 1px solid var(--border); }
.av-text .av-bub { background: transparent; padding: 2px 4px; color: var(--text-2); max-width: 100%; }
.av-in .av-bub { background: var(--surface-2, var(--surface)); border: 1px dashed var(--border); }
.av-user .av-bub { background: var(--ag-blue, #3b7dd8); color: #fff; text-align: left; }
.av-reply .av-bub { background: var(--surface); border: 1px solid var(--ag-blue, #3b7dd8); }
.av-tool { font: 12px ui-monospace, Menlo, monospace; color: var(--text-3); cursor: pointer; padding: 1px 4px; }
.av-tool .av-detail { display: none; white-space: pre-wrap; word-break: break-all; margin: 3px 0 2px 14px; color: var(--text-2); }
.av-tool.open .av-detail { display: block; }
.av-spawn { font-size: 12.5px; color: var(--text-2); padding: 2px 4px; }
.av-spawn a { color: var(--ag-blue, #3b7dd8); cursor: pointer; text-decoration: underline; }
.av-note { font-size: 12px; color: var(--text-3); padding: 2px 4px; }
.av-result { border: 1.5px solid var(--ag-yellow, #c9961a); border-radius: 12px; background: var(--surface); padding: 10px 12px; }
.av-result h5 { margin: 0 0 4px; font-size: 11px; letter-spacing: .05em; text-transform: uppercase; color: var(--ag-yellow, #c9961a); }
.av-result div { white-space: pre-wrap; word-break: break-word; font-size: 13.5px; }
.av-error { border-color: var(--ag-red, #d0453a); } .av-error h5 { color: var(--ag-red, #d0453a); }
.av-foot { border-top: 1px solid var(--border); background: var(--surface); padding: 10px 18px 14px; }
.av-foot .av-col { flex-direction: row; gap: 8px; align-items: flex-end; }
.av-input { flex: 1; resize: none; border: 1px solid var(--border); border-radius: 12px; padding: 9px 12px; font: inherit; font-size: 13.5px; background: var(--bg, #fff); color: var(--text-2); max-height: 140px; }
.av-send { border: 0; border-radius: 10px; background: var(--ag-blue, #3b7dd8); color: #fff; padding: 9px 14px; cursor: pointer; font-weight: 600; }
.av-send:disabled { opacity: .5; cursor: default; }
.av-hint { max-width: 760px; margin: 6px auto 0; padding: 0 18px; font-size: 11.5px; color: var(--text-3); }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const api = () => window.pywebview && window.pywebview.api;
  let view = null;   // {id, el, data, timer, openTools:Set}

  function fmtElapsed(s) {
    s = Math.max(0, Math.round(s));
    return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`;
  }

  function header(d) {
    const label = (window.AGENT_LABEL || {})[d.status] || d.status;
    const t = ((d.ended || Date.now() / 1000) - d.created);
    view.el.querySelector(".av-dot").className = `ag-dot av-dot ${d.status}`;
    view.el.querySelector(".av-name").textContent = d.name + (d.agent_type ? ` (${d.agent_type})` : "") + (d.model ? ` · ${d.model}` : "");
    view.el.querySelector(".av-sub").innerHTML =
      `<span class="ag-status ${esc(d.status)}">${esc(label)}</span> · ${view.internal ? `internal sub-agent of ${esc(d.parent_name || "")}` : `from ${esc(d.parent_name || "orchestrator")}`} · ${fmtElapsed(t)}`;
  }

  function bubble(cls, side, from, text) {
    return `<div class="${cls} ${side}">${from ? `<div class="av-from">${esc(from)}</div>` : ""}<div class="av-bub">${esc(text)}</div></div>`;
  }

  function transcript(d) {
    const msgs = d.messages || [];
    const out = [];
    const hasTask = msgs.some((m) => m.kind === "task");
    if (!hasTask) out.push(bubble("av-task", "av-left", `Task from ${d.parent_name || "orchestrator"}`, d.task));
    msgs.forEach((m, i) => {
      const next = msgs[i + 1];
      const start = out.length;
      switch (m.kind) {
        case "task": out.push(bubble("av-task", "av-left", `Task from ${m.from || d.parent_name || "orchestrator"}`, m.text)); break;
        case "text":
          // the last text of a turn is usually the result itself: don't show it twice
          if (next && ["result", "user_reply"].includes(next.kind) && next.text.trim() === m.text.trim()) break;
          out.push(bubble("av-text", "av-left", "", m.text)); break;
        case "tool":
          out.push(`<div class="av-tool${view.openTools.has(i) ? " open" : ""}" data-i="${i}">▸ ${esc(m.text)}${m.detail ? `<div class="av-detail">${esc(m.detail)}</div>` : ""}</div>`); break;
        case "spawn": out.push(`<div class="av-spawn">⑂ <a data-child="${esc(m.child || "")}">${esc(m.text)}</a></div>`); break;
        case "in": out.push(bubble("av-in", "av-left", `From ${m.from || "an agent"}`, m.text)); break;
        case "out": out.push(`<div class="av-note">→ to ${esc(m.to || "")}: ${esc(m.text)}</div>`); break;
        case "user": out.push(bubble("av-user", "av-right", "You (directly)", m.text)); break;
        case "user_reply": out.push(bubble("av-reply", "av-left", `${d.name}, to you`, m.text)); break;
        case "result": out.push(`<div class="av-result"><h5>Result</h5><div>${esc(m.text)}</div></div>`); break;
        case "error": out.push(`<div class="av-result av-error"><h5>Failed</h5><div>${esc(m.text)}</div></div>`); break;
        case "stopped": out.push(`<div class="av-note">■ ${esc(m.text)}</div>`); break;
        default: out.push(`<div class="av-note">${esc(m.text)}</div>`);
      }
      // 7.1: a data-k key on each item, so the view can keep the reading position across re-renders
      if (out.length > start) out[start] = out[start].replace(/^<div /, `<div data-k="${i}" `);
    });
    if (["running", "idle"].includes(d.status)) out.push(`<div class="av-note">… ${esc(d.activity || "working")}</div>`);
    return out.join("");
  }

  function render(d) {
    if (!view || !d) return;
    view.data = d;
    header(d);
    // 7.1: follow only when at the bottom; otherwise keep the position and show the "New messages" pill
    const n = (d.messages || []).length;
    const html = transcript(d);
    const col = view.el.querySelector(".av-col.av-msgs");
    if (html !== view.html) view.follow.preserve(() => { col.innerHTML = html; });
    view.html = html;
    if (!view.rendered) view.follow.toBottom();
    else if (n > view.count) view.follow.added(n - view.count);
    view.count = n;
    view.rendered = true;
    const st = typeof S !== "undefined" ? S : {};   // the page's state (index.html)
    if (view.internal) {
      view.el.querySelector(".av-hint").textContent = `An internal sub-agent that ${d.parent_name || "a helper"} started itself. Read-only: message ${d.parent_name || "its parent"} instead.`;
      return;
    }
    view.el.querySelector(".av-hint").textContent = st.listening
      ? `The mic is on: what you say now goes to ${d.name}, not the orchestrator.`
      : `Messages go straight to ${d.name}. The orchestrator can see them when asked, but they don't appear in the main chat.`;
  }

  async function refresh() {
    if (!view || !api()) return;
    const d = await api().get_agent(view.id);
    if (d) render(d);
  }

  async function send() {
    const box = view.el.querySelector(".av-input");
    const text = box.value.trim();
    if (!text) return;
    box.value = "";
    view.follow.toBottom();   // 7.1: a typed message jumps to the latest
    const btn = view.el.querySelector(".av-send");
    btn.disabled = true;
    try {
      const r = await api().message_agent(view.id, text);
      if (r && !r.ok) view.el.querySelector(".av-hint").textContent = r.error || "Couldn't send.";
    } finally { btn.disabled = false; refresh(); }
  }

  window.closeAgentView = function () {
    if (!view) return;
    clearInterval(view.timer);
    view.el.remove();
    view = null;
    api() && api().set_direct_agent(null);
  };
  window.agentViewOpen = () => (view ? view.id : null);

  window.openAgentView = function (id) {
    if (view) window.closeAgentView();
    const el = document.createElement("div");
    el.className = "av-overlay";
    el.id = "agent-view";
    el.innerHTML = `
      <div class="av-head"><span class="ag-dot av-dot"></span>
        <div class="av-title"><b class="av-name"></b><span class="av-sub"></span></div>
        <button class="av-close" title="Close (Esc)">✕</button></div>
      <div class="av-body"><div class="av-col av-msgs"></div></div>
      <div class="av-foot"><div class="av-col"><textarea class="av-input" rows="1" placeholder="Message this agent directly…"></textarea>
        <button class="av-send">Send</button></div><div class="av-hint"></div></div>`;
    document.body.appendChild(el);
    view = { id, el, data: null, openTools: new Set(), rendered: false, internal: String(id).includes("#"), count: 0, html: "" };
    view.follow = window.makeFollow(el.querySelector(".av-body"), el.querySelector(".av-msgs"), { pillHost: el.querySelector(".av-foot") });
    if (view.internal) el.querySelector(".av-foot .av-col").style.display = "none";
    el.querySelector(".av-close").onclick = window.closeAgentView;
    el.querySelector(".av-send").onclick = send;
    el.querySelector(".av-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
    });
    el.querySelector(".av-msgs").onclick = (e) => {
      const child = e.target.closest("[data-child]");
      if (child && child.dataset.child) { window.openAgentView(child.dataset.child); return; }
      const tool = e.target.closest(".av-tool");
      if (tool) {
        const i = Number(tool.dataset.i);
        view.openTools.has(i) ? view.openTools.delete(i) : view.openTools.add(i);
        tool.classList.toggle("open");
      }
    };
    view.timer = setInterval(() => view && view.data && header(view.data), 1000);
    const cached = (window.AGENTS || []).find((a) => a.id === id);
    if (cached) render({ ...cached, parent_name: cached.parent === "root" ? "orchestrator" : ((window.AGENTS || []).find((x) => x.id === cached.parent) || {}).name });
    if (!view.internal) api() && api().set_direct_agent(id);
    refresh();
    setTimeout(() => el.querySelector(".av-input").focus(), 0);
  };

  // Esc closes the view (and doesn't also stop the orchestrator)
  window.addEventListener("keydown", (e) => {
    if (view && e.key === "Escape") { e.stopImmediatePropagation(); e.preventDefault(); window.closeAgentView(); }
  }, true);

  // live updates: every "agents" event re-renders the tree; refresh the open view too
  const orig = window.renderAgents;
  window.renderAgents = function (container, tree) {
    orig(container, tree);
    if (view) {
      const base = String(view.id).split("#")[0];
      if (!(tree || []).some((a) => a.id === base)) { window.closeAgentView(); return; }
      refresh();
    }
    if (window.fullTreeOpen && window.fullTreeOpen()) window.renderFullTree();
  };
})();

// 4.6: full-screen tree of every agent: app-spawned helpers and their children, plus the internal
// sub-agents helpers start themselves (Task/Agent tool), marked "internal". Same status colours as the
// sidebar (plus paused). Clicking a node opens its chat view; Esc closes.
(function () {
  const css = `
.ft-overlay { position: fixed; inset: 0; z-index: 900; background: var(--bg, #F7F6F2); display: flex; flex-direction: column; }
.ft-head { display: flex; align-items: center; gap: 10px; padding: 12px 18px; border-bottom: 1px solid var(--border); background: var(--surface); }
.ft-head b { flex: 1; font-size: 15px; color: var(--text-2); }
.ft-body { flex: 1; overflow: auto; padding: 22px 26px 40px; }
.ft-body .ag-wrap { font-size: 14px; max-width: 980px; margin: 0 auto; }
.ft-body .ag-card { padding: 9px 12px; }
.ft-body .ag-act { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.ft-body .ag-tree ul { margin-left: 16px; padding-left: 20px; }
.ft-body .ag-tree ul > li::before { left: -20px; width: 18px; }
.ag-card.internal { border-style: dashed; background: transparent; }
.ag-badge { font-size: 10px; letter-spacing: .04em; text-transform: uppercase; color: var(--text-3); border: 1px dashed var(--border-strong, var(--border)); border-radius: 5px; padding: 0 4px; }
.ag-fullbtn { border: 1px solid var(--border); background: var(--surface); color: var(--text-2); border-radius: 8px; font-size: 12px; padding: 4px 9px; cursor: pointer; }
.ft-stats { font-size: 12px; color: var(--text-3); }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let el = null;
  const LIVE = ["waiting_approval", "running", "idle", "paused", "interrupted"];

  function node(n) {
    const label = (window.AGENT_LABEL || {})[n.status] || n.status;
    const li = document.createElement("li");
    li.dataset.id = n.id;
    li.innerHTML = `<div class="ag-card ${n.internal ? "internal" : ""} ${n.status === "paused" ? "paused" : ""}" data-open="${esc(n.id)}" title="Open ${esc(n.name)}">
        <span class="ag-dot ${esc(n.status)}"></span>
        <div class="ag-main"><div class="ag-line1"><span class="ag-name">${esc(n.name)}</span>
          ${n.agent_type ? `<span class="ag-type">${esc(n.agent_type)}</span>` : ""}
          ${n.model ? `<span class="ag-type ag-model" title="Model">${esc(n.model)}</span>` : ""}
          ${n.internal ? `<span class="ag-badge">internal</span>` : ""}
          <span class="ag-status ${esc(n.status)}">${esc(label)}</span></div>
          <div class="ag-act">${esc(n.activity || "")}</div></div></div>`;
    return li;
  }

  window.renderFullTree = function () {
    if (!el) return;
    const tree = window.agentsShown ? window.agentsShown(window.AGENTS || []) : (window.AGENTS || []);
    const ids = new Set(tree.map((a) => a.id));
    const kids = {};
    for (const a of tree) {
      const p = ids.has(a.parent) ? a.parent : "__top";
      (kids[p] = kids[p] || []).push(a);
    }
    for (const k in kids) kids[k].sort((x, y) => x.created - y.created);
    const nInternal = tree.reduce((n, a) => n + (a.internal || []).length, 0);
    const live = tree.filter((a) => LIVE.includes(a.status)).length;
    el.querySelector(".ft-stats").textContent = `${tree.length} helper${tree.length === 1 ? "" : "s"} · ${nInternal} internal sub-agent${nInternal === 1 ? "" : "s"} · ${live} active`;
    const build = (a) => {
      const li = node(a);
      const children = (kids[a.id] || []).map(build).concat((a.internal || []).map(node));
      if (children.length) { const ul = document.createElement("ul"); children.forEach((c) => ul.appendChild(c)); li.appendChild(ul); }
      return li;
    };
    const wrap = document.createElement("div");
    wrap.className = "ag-wrap";
    wrap.innerHTML = `<div class="ag-legend">
        <span><i class="ag-dot running"></i>working</span><span><i class="ag-dot done"></i>done / idle</span>
        <span><i class="ag-dot error"></i>failed</span><span><i class="ag-dot waiting_approval"></i>needs approval</span>
        <span><i class="ag-dot paused"></i>paused: limit</span><span><i class="ag-dot interrupted"></i>interrupted</span>
        <span><span class="ag-badge">internal</span> started by a helper itself</span></div>`;
    const root = document.createElement("ul");
    root.className = "ag-tree";
    const rli = document.createElement("li");
    rli.innerHTML = `<div class="ag-card root"><span class="ag-dot done"></span><div class="ag-main"><div class="ag-line1">
        <span class="ag-name">orchestrator</span><span class="ag-status" style="color:var(--text-3)">${live} active</span></div></div></div>`;
    const ul = document.createElement("ul");
    (kids.__top || []).forEach((a) => ul.appendChild(build(a)));
    if (!tree.length) ul.innerHTML = `<li><div class="ag-empty">No helper agents yet.</div></li>`;
    rli.appendChild(ul);
    root.appendChild(rli);
    wrap.appendChild(root);
    el.querySelector(".ft-body").replaceChildren(wrap);
  };

  window.fullTreeOpen = () => !!el;
  window.closeFullTree = function () { if (el) { el.remove(); el = null; } };
  window.openFullTree = function () {
    if (el) return window.renderFullTree();
    el = document.createElement("div");
    el.className = "ft-overlay";
    el.id = "full-tree";
    el.innerHTML = `<div class="ft-head"><b>All agents</b><span class="ft-stats"></span>
      <button class="av-close" title="Close (Esc)">✕</button></div><div class="ft-body"></div>`;
    document.body.appendChild(el);
    el.querySelector(".av-close").onclick = window.closeFullTree;
    el.querySelector(".ft-body").onclick = (e) => {
      const c = e.target.closest("[data-open]");
      if (c && window.openAgentView) window.openAgentView(c.dataset.open);
    };
    window.renderFullTree();
  };
  // Esc: the agent view (z-index above) closes first; then the full tree
  window.addEventListener("keydown", (e) => {
    if (el && e.key === "Escape" && !(window.agentViewOpen && window.agentViewOpen())) {
      e.stopImmediatePropagation(); e.preventDefault(); window.closeFullTree();
    }
  }, true);
})();
