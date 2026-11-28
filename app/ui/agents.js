// Items 9/11: the agent view. window.renderAgents(container, tree) draws the live tree of helper agents
// (flat list from the engine's "agents" event: id, name, parent, depth, status, activity, task, why,
// result, messages, created). Expanded rows stay expanded across re-renders.
(function () {
  const css = `
.ag-wrap { font-size: 13px; color: var(--text-2); }
.ag-empty { color: var(--text-3); padding: 8px 2px; font-size: 12.5px; }
.ag-root { display: flex; align-items: center; gap: 8px; padding: 6px 2px; color: var(--text-2); font-weight: 600; }
.ag-node { border: 1px solid var(--border); background: var(--surface); border-radius: 10px; margin: 6px 0; overflow: hidden; }
.ag-head { display: flex; align-items: center; gap: 8px; padding: 7px 9px; cursor: pointer; }
.ag-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; background: var(--text-3); }
.ag-dot.running { background: var(--accent); animation: ag-pulse 1.2s ease-in-out infinite; }
.ag-dot.waiting_approval { background: var(--warn); animation: ag-pulse 1.6s ease-in-out infinite; }
.ag-dot.idle { background: var(--warn); }
.ag-dot.done { background: var(--accent); }
.ag-dot.error { background: var(--danger); }
.ag-dot.stopped { background: var(--text-3); }
@keyframes ag-pulse { 50% { opacity: .35; } }
.ag-name { font-weight: 600; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ag-status { font-size: 11px; color: var(--text-3); white-space: nowrap; }
.ag-spacer { flex: 1; }
.ag-stop { border: 1px solid var(--border); background: transparent; color: var(--danger); border-radius: 6px;
  font-size: 11px; padding: 2px 7px; cursor: pointer; }
.ag-stop:hover { background: var(--accent-soft); }
.ag-act { padding: 0 9px 7px 25px; color: var(--text-3); font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ag-body { border-top: 1px solid var(--border); padding: 8px 10px; display: none; }
.ag-node.open .ag-body { display: block; }
.ag-sec { margin-bottom: 8px; }
.ag-sec h4 { margin: 0 0 3px; font-size: 10.5px; text-transform: uppercase; letter-spacing: .04em; color: var(--text-3); font-weight: 600; }
.ag-pre { white-space: pre-wrap; word-break: break-word; color: var(--text-2); font-size: 12.5px; max-height: 220px; overflow: auto; }
.ag-result { background: var(--accent-soft); border-radius: 8px; padding: 6px 8px; }
.ag-msg { font-size: 12px; padding: 2px 0; color: var(--text-2); word-break: break-word; }
.ag-msg b { color: var(--text-3); font-weight: 600; margin-right: 4px; }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const open = new Set();
  const LABEL = { waiting_approval: "needs approval", running: "working", idle: "waiting for helpers",
                  done: "done", error: "failed", stopped: "stopped" };
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const KIND = { task: "task", text: "said", tool: "tool", in: "in", out: "out", result: "result",
                 error: "error", stopped: "stopped" };

  function msgLine(m) {
    let who = KIND[m.kind] || m.kind;
    if (m.kind === "in" && m.from) who = "from " + m.from;
    if (m.kind === "out" && m.to) who = "to " + m.to;
    const text = String(m.text || "");
    return `<div class="ag-msg"><b>${esc(who)}</b>${esc(text.length > 300 ? text.slice(0, 300) + "…" : text)}</div>`;
  }

  // order the flat list depth-first so children sit under their parent
  function ordered(tree) {
    const ids = new Set(tree.map((a) => a.id));
    const kids = {};
    for (const a of tree) {
      const p = ids.has(a.parent) ? a.parent : "__top";
      (kids[p] = kids[p] || []).push(a);
    }
    const out = [];
    const walk = (p) => (kids[p] || []).sort((x, y) => x.created - y.created).forEach((a) => { out.push(a); walk(a.id); });
    walk("__top");
    return out;
  }

  window.renderAgents = function (container, tree) {
    if (!container) return;
    tree = tree || [];
    const wrap = document.createElement("div");
    wrap.className = "ag-wrap";
    if (!tree.length) {
      wrap.innerHTML = `<div class="ag-empty">No helper agents. Ask Claude to hand a long task to a helper.</div>`;
      container.replaceChildren(wrap);
      return;
    }
    wrap.innerHTML = `<div class="ag-root"><span class="ag-dot done"></span>orchestrator</div>`;
    for (const a of ordered(tree)) {
      const node = document.createElement("div");
      node.className = "ag-node" + (open.has(a.id) ? " open" : "");
      node.style.marginLeft = `${Math.max(0, (a.depth || 1)) * 14}px`;
      const live = ["waiting_approval", "running", "idle"].includes(a.status);
      const msgs = (a.messages || []).filter((m) => m.kind !== "result");
      node.innerHTML = `
        <div class="ag-head">
          <span class="ag-dot ${esc(a.status)}"></span>
          <span class="ag-name" title="${esc(a.id)}">${esc(a.name)}</span>
          <span class="ag-status">${esc(LABEL[a.status] || a.status)}</span>
          <span class="ag-spacer"></span>
          ${live ? `<button class="ag-stop" title="Stop this agent and its helpers">Stop</button>` : ""}
        </div>
        <div class="ag-act">${esc(a.activity || "")}</div>
        <div class="ag-body">
          ${a.why ? `<div class="ag-sec"><h4>Why</h4><div class="ag-pre">${esc(a.why)}</div></div>` : ""}
          <div class="ag-sec"><h4>Task</h4><div class="ag-pre">${esc(a.task)}</div></div>
          ${a.result ? `<div class="ag-sec"><h4>Result</h4><div class="ag-pre ag-result">${esc(a.result)}</div></div>` : ""}
          ${msgs.length ? `<div class="ag-sec"><h4>Activity</h4>${msgs.map(msgLine).join("")}</div>` : ""}
        </div>`;
      node.querySelector(".ag-head").onclick = (e) => {
        if (e.target.closest(".ag-stop")) return;
        if (open.has(a.id)) open.delete(a.id); else open.add(a.id);
        node.classList.toggle("open");
      };
      const stop = node.querySelector(".ag-stop");
      if (stop) stop.onclick = () => {
        stop.disabled = true;
        window.pywebview && window.pywebview.api.stop_agent(a.id);
      };
      wrap.appendChild(node);
    }
    container.replaceChildren(wrap);
  };
})();
