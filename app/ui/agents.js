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
@keyframes ag-pulse { 0%, 100% { box-shadow: 0 0 0 0 rgba(47,158,91,.55); } 50% { box-shadow: 0 0 0 4px rgba(47,158,91,0); opacity: .6; } }
.ag-caret { border: 0; background: transparent; color: var(--text-3); width: 16px; padding: 0; cursor: pointer; font-size: 11px; flex: none; }
.ag-caret.none { visibility: hidden; }
.ag-count { font-size: 10.5px; color: var(--text-3); background: var(--surface-2, var(--border)); border-radius: 99px; padding: 0 6px; white-space: nowrap; }
.ag-stop { border: 1px solid var(--border); background: transparent; color: var(--ag-red); border-radius: 6px;
  font-size: 11px; padding: 2px 7px; cursor: pointer; flex: none; }
.ag-stop:hover { background: var(--accent-soft); }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const collapsed = new Set();
  const LABEL = { waiting_approval: "needs approval", running: "working", idle: "waiting for helpers",
                  done: "done", error: "failed", stopped: "stopped" };
  const LIVE = ["waiting_approval", "running", "idle"];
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
      <div class="ag-card" title="Open ${esc(a.name)}">
        <button class="ag-caret ${n ? "" : "none"}" title="Collapse / expand">${collapsed.has(a.id) ? "▸" : "▾"}</button>
        <span class="ag-dot ${esc(a.status)}"></span>
        <div class="ag-main">
          <div class="ag-line1">
            <span class="ag-name">${esc(a.name)}</span>
            ${a.agent_type ? `<span class="ag-type">${esc(a.agent_type)}</span>` : ""}
            ${n && collapsed.has(a.id) ? `<span class="ag-count">${n} helper${n > 1 ? "s" : ""}</span>` : ""}
            <span class="ag-status ${esc(a.status)}">${esc(LABEL[a.status] || a.status)}</span>
          </div>
          <div class="ag-act">${esc(a.activity || "")}</div>
        </div>
        ${live ? `<button class="ag-stop" title="Stop this agent and its helpers">Stop</button>` : ""}
      </div>`;
    const c = li.querySelector(".ag-card");
    c.onclick = (e) => {
      if (e.target.closest(".ag-stop")) {
        e.target.disabled = true;
        window.pywebview && window.pywebview.api.stop_agent(a.id);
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
    tree = tree || [];
    const wrap = document.createElement("div");
    wrap.className = "ag-wrap";
    if (!tree.length) {
      wrap.innerHTML = `<div class="ag-empty">No helper agents. Ask Claude to hand a long task to a helper.</div>`;
      container.replaceChildren(wrap);
      return;
    }
    wrap.innerHTML = `<div class="ag-legend">
        <span><i class="ag-dot running"></i>working</span><span><i class="ag-dot done"></i>done / idle</span>
        <span><i class="ag-dot error"></i>failed</span><span><i class="ag-dot waiting_approval"></i>needs approval</span></div>`;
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
