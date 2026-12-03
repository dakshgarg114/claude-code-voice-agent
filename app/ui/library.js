// Round 2, R5: the "Agents & Skills" panel. window.renderLibrary(container) loads the workspace's agent
// types (.claude/agents) and skills (.claude/skills) through the lib_* Api methods and draws two tabs:
// list, New form, and per item: raw-file editor + Save, Start agent, Duplicate, Disable/Enable, Delete.
(function () {
  const css = `
.lib-tabs { display: flex; gap: 2px; margin-bottom: 8px; }
.lib-tab { flex: 1; font-size: 12.5px; padding: 5px 4px; border-radius: 8px; color: var(--text-2); border: 1px solid var(--border); }
.lib-tab.on { background: var(--accent-soft); color: var(--accent); border-color: transparent; font-weight: 500; }
.lib-bar { display: flex; gap: 6px; align-items: center; margin: 4px 0 8px; flex-wrap: wrap; }
.lib-msg { font-size: 12px; color: var(--text-3); min-height: 15px; margin-bottom: 4px; word-break: break-word; }
.lib-msg.err { color: var(--danger); }
.lib-item { border: 1px solid var(--border); background: var(--surface); border-radius: 10px; margin: 6px 0; overflow: hidden; }
.lib-item.off { opacity: .55; }
.lib-head { padding: 7px 9px; cursor: pointer; }
.lib-name { font-weight: 600; font-size: 13px; color: var(--text); }
.lib-off { font-size: 11px; color: var(--text-3); margin-left: 6px; font-weight: 400; }
.lib-desc { font-size: 12px; color: var(--text-2); margin-top: 2px; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.lib-tools { font-size: 11px; color: var(--text-3); margin-top: 3px; font-family: ui-monospace, Menlo, monospace; }
.lib-body { border-top: 1px solid var(--border); padding: 8px 9px; }
.lib-body .btn, .lib-bar .btn, .lib-form .btn { font-size: 12px; padding: 4px 9px; }
.lib-body .btn.danger { color: var(--danger); }
.lib-body .btn.primary, .lib-form .btn.primary { background: var(--accent); color: var(--accent-text); border-color: transparent; }
.lib-row { display: flex; gap: 6px; align-items: center; margin: 6px 0; flex-wrap: wrap; }
.lib-input, .lib-area { width: 100%; box-sizing: border-box; border: 1px solid var(--border); border-radius: 8px; padding: 5px 8px;
  background: var(--surface); color: var(--text); font: inherit; font-size: 12.5px; }
.lib-area { min-height: 90px; resize: vertical; }
.lib-editor { min-height: 220px; font: 12px/1.5 ui-monospace, Menlo, monospace; }
.lib-form { border: 1px solid var(--border); border-radius: 10px; padding: 8px 9px; margin-bottom: 8px; background: var(--surface); }
.lib-form label { display: block; font-size: 11.5px; color: var(--text-3); margin: 6px 0 2px; }
.lib-checks { display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 12px; color: var(--text-2); }
.lib-checks label { display: inline-flex; gap: 4px; align-items: center; margin: 0; font-size: 12px; color: var(--text-2); }
.lib-badge { font-size: 10.5px; color: var(--accent); background: var(--accent-soft); border-radius: 6px; padding: 1px 6px; margin-left: 6px; font-weight: 500; }
.lib-item.missing { border-style: dashed; }
.lib-item.helper .lib-name::before { content: "★ "; color: var(--accent); }
.lib-sec { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--text-3); margin: 10px 2px 2px; font-weight: 600; }
.lib-root { font-size: 11px; color: var(--text-3); word-break: break-all; margin-top: 10px; }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  const TOOLS = ["Read", "Grep", "Glob", "Edit", "Write", "Bash", "WebSearch", "WebFetch"];
  const DEFAULT_TOOLS = ["Read", "Grep", "Glob"];
  const L = window.LIB = {
    tab: "agents", data: { agents: [], skills: [], root: "" }, sel: null, content: "", dirty: false,
    form: null, mode: null, msg: "", err: false, container: null, helper: null,
  };
  const api = () => window.pywebview && window.pywebview.api;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const kindOf = (tab) => (tab === "agents" ? "agent" : "skill");
  const say = (msg, err) => { L.msg = msg || ""; L.err = !!err; };

  // 10.2: the helper agents' default prompt (settings.helper_prompt; "" = CVA's default) as a pinned entry
  const HELPER = "__helper__";
  async function loadHelper() {
    if (!api().context_info) return;
    const c = await api().context_info();
    L.helper = c ? { text: c.helper || c.default_helper || "", custom: !!c.helper, def: c.default_helper || "" } : null;
  }
  function helperHtml() {
    const h = L.helper;
    if (!h) return "";
    const open = L.sel === HELPER;
    const body = open ? `<div class="lib-body">
        <div class="lib-desc" style="-webkit-line-clamp:unset">Added to every new helper agent's system prompt. About ${Math.ceil(L.content.length / 4)} tokens.</div>
        <textarea class="lib-area lib-editor" id="lib-editor" spellcheck="false" ${window.__PHONE ? "readonly" : ""}>${esc(L.content)}</textarea>
        <div class="lib-row"><button class="btn primary" data-act="hsave" id="lib-save" ${L.dirty ? "" : "disabled"}>Save</button>
          <button class="btn" data-act="hreset" ${h.custom ? "" : "disabled"}>Reset to default</button></div></div>` : "";
    return `<div class="lib-item helper" data-id="${HELPER}"><div class="lib-head"><span class="lib-name">Helper agent</span>
      <span class="lib-badge">${h.custom ? "edited" : "default"}</span>
      <div class="lib-desc">The default prompt every helper agent starts with. Applies to new helpers.</div></div>${body}</div>`;
  }

  async function load() {
    await loadHelper();
    const r = await api().lib_list();
    if (r && r.ok) L.data = r; else say((r && r.error) || "Couldn't read the workspace.", true);
    const items = L.data[L.tab] || [];
    if (L.sel && L.sel !== HELPER && !items.some((it) => it.id === L.sel && !it.missing)) { L.sel = null; L.dirty = false; }
  }

  async function select(id) {
    if (L.sel === id) { if (L.dirty && !window.confirm("Discard unsaved changes?")) return; L.sel = null; L.dirty = false; draw(); return; }
    if (L.dirty && !window.confirm("Discard unsaved changes?")) return;
    if (id === HELPER) { L.sel = id; L.dirty = false; L.mode = null; L.content = L.helper ? L.helper.text : ""; say(""); draw(); return; }
    const it = (L.data[L.tab] || []).find((x) => x.id === id);
    if (it && it.missing) { L.sel = id; L.dirty = false; L.mode = null; L.content = ""; say(""); draw(); return; }
    const r = await api().lib_read(kindOf(L.tab), id);
    L.sel = id; L.dirty = false; L.mode = null; L.content = r.ok ? r.content : "";
    say(r.ok ? "" : r.error, !r.ok);
    draw();
  }

  async function act(promise, okMsg, after) {
    const r = await promise;
    say(r.ok ? okMsg(r) : r.error, !r.ok);
    if (r.ok && after) await after(r);
    await load();
    draw();
    return r;
  }

  function formHtml() {
    const agent = L.form === "agent";
    const checks = agent ? `<label>Tools</label><div class="lib-checks">${TOOLS.map((t) =>
      `<label><input type="checkbox" class="lib-tool" value="${t}" ${DEFAULT_TOOLS.includes(t) ? "checked" : ""}>${t}</label>`).join("")}</div>
      <input class="lib-input" id="lib-f-extra" placeholder="More tools, comma separated (or 'all')" style="margin-top:4px">` : "";
    return `<div class="lib-form" id="lib-form">
      <b style="font-size:13px">New ${agent ? "agent type" : "skill"}</b>
      <label>Name</label><input class="lib-input" id="lib-f-name" placeholder="${agent ? "e.g. test runner" : "e.g. weekly summary"}">
      <label>Description (what it does, when to use it)</label><input class="lib-input" id="lib-f-desc">
      ${checks}
      <label>Instructions</label><textarea class="lib-area" id="lib-f-inst" placeholder="${agent ? "You are a ... Do ... Return ..." : "1. ...\n2. ..."}"></textarea>
      <div class="lib-row"><button class="btn primary" id="lib-f-ok">Create</button><button class="btn" id="lib-f-cancel">Cancel</button></div>
    </div>`;
  }

  function itemHtml(it) {
    const open = L.sel === it.id;
    const agent = it.kind === "agent";
    let body = "";
    if (open && it.missing) {
      body = `<div class="lib-body"><div class="lib-row"><span style="font-size:12px;color:var(--text-2)">One of CVA's built-in agent types. It isn't in this workspace any more.</span></div>
        <div class="lib-row"><button class="btn primary" data-act="restore">Add to workspace</button></div></div>`;
    } else if (open) {
      const start = L.mode === "start" ? `<div class="lib-row"><input class="lib-input" id="lib-task" placeholder="What should the ${esc(it.name)} agent do?">
          <button class="btn primary" id="lib-task-go">Start</button><button class="btn" id="lib-task-cancel">Cancel</button></div>` : "";
      const del = L.mode === "delete" ? `<div class="lib-row"><span style="font-size:12px">Move “${esc(it.id)}” to the Trash?</span>
          <button class="btn danger" id="lib-del-yes">Delete</button><button class="btn" id="lib-del-no">Cancel</button></div>` : "";
      body = `<div class="lib-body">
        <div class="lib-row">
          ${agent && it.enabled ? `<button class="btn primary" data-act="start">Start agent</button>` : ""}
          <button class="btn" data-act="dup">Duplicate</button>
          <button class="btn" data-act="toggle">${it.enabled ? "Disable" : "Enable"}</button>
          <button class="btn danger" data-act="delete">Delete</button>
          ${it.builtin && !it.is_default ? `<button class="btn" data-act="restore">Reset to default</button>` : ""}
        </div>
        ${start}${del}
        <textarea class="lib-area lib-editor" id="lib-editor" spellcheck="false">${esc(L.content)}</textarea>
        <div class="lib-row"><button class="btn" data-act="save" id="lib-save" ${L.dirty ? "" : "disabled"}>Save</button>
          <span class="lib-tools">${esc(it.path)}</span></div>
      </div>`;
    }
    const badge = it.builtin ? `<span class="lib-badge">${it.missing ? "built in · removed" : it.is_default ? "built in" : "built in · edited"}</span>` : "";
    return `<div class="lib-item${it.enabled ? "" : " off"}${it.missing ? " missing" : ""}" data-id="${esc(it.id)}">
      <div class="lib-head"><span class="lib-name">${esc(it.name)}</span>${badge}${it.enabled || it.missing ? "" : '<span class="lib-off">disabled</span>'}
        <div class="lib-desc">${esc(it.description || "(no description)")}</div>
        ${agent ? `<div class="lib-tools">tools: ${esc((it.tools || []).join(", ") || "all")}</div>` : ""}
      </div>${body}</div>`;
  }

  function draw() {
    const c = L.container;
    if (!c) return;
    const items = L.data[L.tab] || [];
    const kind = kindOf(L.tab);
    c.innerHTML = `<div class="lib-tabs">
        <button class="lib-tab ${L.tab === "agents" ? "on" : ""}" data-tab="agents">Agents</button>
        <button class="lib-tab ${L.tab === "skills" ? "on" : ""}" data-tab="skills">Skills</button></div>
      <div class="lib-bar"><button class="btn" id="lib-new">+ New ${kind === "agent" ? "agent" : "skill"}</button>
        <button class="btn" id="lib-refresh">Refresh</button></div>
      <div class="lib-msg${L.err ? " err" : ""}" id="lib-msg">${esc(L.msg)}</div>
      ${L.form ? formHtml() : ""}
      <div class="lib-list" id="lib-list">${L.tab === "agents" ? helperHtml() + '<div class="lib-sec">Agent types</div>' : ""}${items.length ? items.map(itemHtml).join("") :
        `<div class="usmall">No ${L.tab} in this workspace yet.</div>`}</div>
      <div class="lib-root">${esc(L.data.root || "")}</div>`;
    wire(c, kind);
  }

  function wire(c, kind) {
    c.querySelectorAll(".lib-tab").forEach((b) => b.onclick = async () => {
      if (L.dirty && !window.confirm("Discard unsaved changes?")) return;
      L.tab = b.dataset.tab; L.sel = null; L.dirty = false; L.form = null; L.mode = null; say("");
      draw();
    });
    c.querySelector("#lib-new").onclick = () => { L.form = L.form ? null : kind; draw(); if (L.form) c.querySelector("#lib-f-name").focus(); };
    c.querySelector("#lib-refresh").onclick = async () => { say(""); await load(); draw(); };
    c.querySelectorAll(".lib-head").forEach((h) => h.onclick = () => select(h.parentElement.dataset.id));
    const form = c.querySelector("#lib-form");
    if (form) {
      c.querySelector("#lib-f-cancel").onclick = () => { L.form = null; draw(); };
      c.querySelector("#lib-f-ok").onclick = async () => {
        const v = (id) => (c.querySelector(id) || {}).value || "";
        let tools = null;
        if (L.form === "agent") {
          tools = [...c.querySelectorAll(".lib-tool:checked")].map((x) => x.value)
            .concat(v("#lib-f-extra").split(",").map((s) => s.trim()).filter(Boolean)).join(", ");
        }
        const r = await api().lib_create(L.form, v("#lib-f-name"), v("#lib-f-desc"), v("#lib-f-inst"), tools);
        if (!r.ok) { say(r.error, true); c.querySelector("#lib-msg").textContent = r.error; c.querySelector("#lib-msg").className = "lib-msg err"; return; }
        L.form = null; say(`Created ${r.id}.`);
        await load(); L.sel = null; await select(r.id);
      };
    }
    if (L.sel === HELPER) {
      const ed = c.querySelector("#lib-editor");
      if (!ed) return;
      ed.oninput = () => { L.content = ed.value; L.dirty = true; c.querySelector("#lib-save").disabled = false; };
      const setHelper = async (text, msg) => {
        const t = text.trim();
        await api().update_settings({ helper_prompt: L.helper && t === L.helper.def.trim() ? "" : t });
        await loadHelper(); L.content = L.helper ? L.helper.text : ""; L.dirty = false; say(msg); draw();
      };
      c.querySelector('[data-act="hsave"]').onclick = () => setHelper(L.content, "Saved. Applies to new helpers.");
      c.querySelector('[data-act="hreset"]').onclick = () => setHelper("", "Back to the default. Applies to new helpers.");
      return;
    }
    const it = (L.data[L.tab] || []).find((x) => x.id === L.sel);
    if (!it) return;
    const restore = c.querySelector('[data-act="restore"]');
    if (restore) restore.onclick = async () => {
      if (!it.missing && !window.confirm(`Put “${it.name}” back to CVA's default text? Your changes to it are lost.`)) return;
      const r = await act(api().lib_restore("agent", it.id), () => (it.missing ? `Added ${it.id} back.` : `${it.id} is back to the default.`));
      if (r.ok) { L.dirty = false; const rr = await api().lib_read("agent", it.id); if (rr.ok) L.content = rr.content; draw(); }
    };
    if (it.missing) return;
    const ed = c.querySelector("#lib-editor");
    ed.oninput = () => { L.content = ed.value; L.dirty = true; c.querySelector("#lib-save").disabled = false; };
    const k = it.kind, id = it.id;
    c.querySelectorAll("[data-act]").forEach((b) => b.dataset.act !== "restore" && (b.onclick = async () => {
      const a = b.dataset.act;
      if (a === "save") {
        await act(api().lib_save(k, id, L.content), () => "Saved.", async () => { L.dirty = false; });
      } else if (a === "dup") {
        const r = await act(api().lib_duplicate(k, id), (r) => `Duplicated as ${r.id}.`);
        if (r.ok) { L.sel = null; L.dirty = false; await select(r.id); }
      } else if (a === "toggle") {
        await act(api().lib_set_enabled(k, id, !it.enabled), (r) => `${r.id} ${r.enabled ? "enabled" : "disabled"}.`);
        if (L.sel === id) { const r = await api().lib_read(k, id); if (r.ok && !L.dirty) L.content = r.content; draw(); }
      } else if (a === "start" || a === "delete") {
        L.mode = L.mode === a ? null : a; draw();
        if (L.mode === "start") c.querySelector("#lib-task").focus();
      }
    }));
    const go = c.querySelector("#lib-task-go");
    if (go) {
      const start = async () => {
        const task = c.querySelector("#lib-task").value.trim();
        if (!task) return;
        go.disabled = true;
        const r = await api().lib_start_agent(it.name, task);
        L.mode = r.ok ? null : "start";
        say(r.ok ? `Started a ${it.name} agent.` : `Couldn't start it: ${r.error}`, !r.ok);
        draw();
      };
      go.onclick = start;
      c.querySelector("#lib-task").onkeydown = (e) => { if (e.key === "Enter") start(); };
      c.querySelector("#lib-task-cancel").onclick = () => { L.mode = null; draw(); };
    }
    const yes = c.querySelector("#lib-del-yes");
    if (yes) {
      yes.onclick = () => act(api().lib_delete(k, id), (r) => `Moved ${r.id} to the Trash.`, async () => { L.sel = null; L.dirty = false; L.mode = null; });
      c.querySelector("#lib-del-no").onclick = () => { L.mode = null; draw(); };
    }
  }

  // (Re)load and draw the panel into container.
  window.renderLibrary = async function (container, tab) {
    if (container) L.container = container;
    if (tab) L.tab = tab;
    if (!api()) return;
    await load();
    if (L.sel === HELPER && !L.dirty) L.content = L.helper ? L.helper.text : "";
    else if (L.sel && !L.dirty) {
      const r = await api().lib_read(kindOf(L.tab), L.sel);
      if (r.ok) L.content = r.content;
    }
    if (L.form && L.container.querySelector("#lib-form")) return;   // don't wipe a half-filled form
    draw();
  };
})();
