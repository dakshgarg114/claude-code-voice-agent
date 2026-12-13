// 7.3: in-app updates. The banner under the top bar ("CVA 1.x is available. What's new · Update · Later"),
// download/verify/install progress, the "What's new" dialog, and Settings > General > Updates.
// The engine does the work (app/updater.py); it sends {type: "update", update: status} events.
(function () {
  let U = null;          // the latest status from the engine
  let later = false;     // "Later": hide the banner until the next launch or a newer version
  let laterFor = null;
  const BUSY = { downloading: "Downloading", verifying: "Checking the download", unpacking: "Unpacking",
                 checking: "Checking the app", installing: "Installing: CVA quits and opens again" };
  const el = (id) => document.getElementById(id);
  const A = () => (typeof api !== "undefined" && api) || (window.pywebview && window.pywebview.api);
  const phone = () => false;   // 11.1a: the phone can start an update too (CVA restarts; the page reconnects)

  function ago(t) {
    if (!t) return "never";
    const s = Math.max(0, Date.now() / 1000 - t);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }
  function mb(n) { return n ? `${Math.round(n / 1e6)} MB` : ""; }

  function render() {
    if (!U) return;
    const job = U.job || {};
    const busy = job.phase in BUSY;
    const bar = el("update-bar");
    const text = el("update-text");
    let show = false;
    bar.classList.toggle("err", job.phase === "error");
    el("update-prog").hidden = !busy;
    if (busy) {
      show = true;
      const pct = job.phase === "downloading" && job.progress ? ` ${Math.round(job.progress * 100)}%` : "";
      text.textContent = `${BUSY[job.phase]} CVA ${job.version || U.latest}…${pct}`;
      el("update-prog-fill").style.width = `${Math.round((job.progress || 0) * 100)}%`;
    } else if (job.phase === "error") {
      show = true;
      // 9.1: the step it failed at and the full error (the details are also in CVA.log, "update:" lines)
      const STEP = { downloading: "downloading", verifying: "checking the download", unpacking: "unpacking",
                     checking: "checking the app", installing: "starting the install" };
      const at = STEP[job.step] ? ` while ${STEP[job.step]}` : "";
      text.textContent = `The update didn't work${at}: ${job.error}`;
    } else if (U.available && !U.skipped && !(later && laterFor === U.latest)) {
      show = true;
      text.textContent = `CVA ${U.latest} is available.` + (U.size ? ` (${mb(U.size)})` : "");
    }
    el("update-notes").hidden = busy || job.phase === "error" || !U.notes;
    el("update-go").hidden = busy || phone() || job.phase === "error";
    el("update-go").textContent = U.can_install ? "Update" : "How to update";
    el("update-page").hidden = job.phase !== "error";
    el("update-later").hidden = busy;
    el("update-later").textContent = job.phase === "error" ? "Dismiss" : "Later";
    bar.hidden = !show;
    // Settings > General > Updates
    let info = `This is CVA ${U.current}`;
    if (U.latest) info += U.available ? ` · CVA ${U.latest} is available` : ` · the latest release is ${U.latest}`;
    info += ` · checked ${ago(U.checked_at)}`;
    if (U.error) info += ` · ${U.error}`;
    el("set-update-info").textContent = info;
    const note = el("set-update-note");
    note.hidden = !U.dev_note;
    note.textContent = U.dev_note || "";
    el("set-update-go").hidden = !U.available || busy || phone();
    el("set-update-go").textContent = U.can_install ? `Update to ${U.latest}…` : "How to update";
    el("set-update-auto").checked = U.auto !== false;
    el("set-update-check").disabled = busy || phone();
    el("set-update-auto").disabled = phone();
  }

  window.onUpdateEvent = function (u) {
    if (!u) return;
    U = u;
    render();
  };
  window.updateState = () => U;   // tests

  async function check() {
    const b = el("set-update-check");
    b.disabled = true;
    b.textContent = "Checking…";
    try { U = await A().update_check(); } finally { b.textContent = "Check for updates"; b.disabled = false; }
    render();
    return U;
  }

  async function start() {
    if (!U) return;
    if (!U.can_install) { alert(U.dev_note || "Updates install only in the CVA release app."); return; }
    if (!confirm(`Update CVA from ${U.current} to ${U.latest}?\n\nCVA downloads the release, checks it, then quits and ` +
                 "opens again. Your chats are saved and helper agents keep running.")) return;
    el("update-dlg").open && el("update-dlg").close();
    const r = await A().update_start();
    if (r && !r.ok) alert(r.error || "The update couldn't start.");
  }

  function notes() {
    if (!U) return;
    el("update-dlg-title").textContent = `What's new in CVA ${U.latest || ""}`;
    el("update-dlg-notes").innerHTML = typeof md === "function" ? md(U.notes || "No release notes.") : "";
    el("update-dlg-go").hidden = !U.available || phone();
    el("update-dlg-go").textContent = U.can_install ? "Update" : "How to update";
    el("update-dlg-skip").hidden = !U.available;
    el("update-dlg").showModal();
  }
  function page() { if (U && U.url) A().open_url(U.url); }

  function wire() {
    el("update-go").onclick = start;
    el("update-notes").onclick = notes;
    el("update-page").onclick = page;
    el("update-later").onclick = () => {
      if (U && U.job && U.job.phase === "error") { U.job = { phase: "idle" }; render(); return; }
      later = true; laterFor = U && U.latest; render();
    };
    el("update-dlg-close").onclick = () => el("update-dlg").close();
    el("update-dlg-go").onclick = start;
    el("update-dlg-page").onclick = page;
    el("update-dlg-skip").onclick = async () => {
      U = await A().update_skip(U.latest);
      el("update-dlg").close();
      render();
    };
    el("set-update-check").onclick = check;
    el("set-update-go").onclick = start;
    el("set-update-auto").onchange = async (e) => { U = await A().update_set_auto(e.target.checked); render(); };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();
  window.UpdateUI = { check, start, notes, render };
})();
