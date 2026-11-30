// 7.1: chat auto-scroll that never steals the reading position.
//
// window.makeFollow(scroller, content, {pillHost}) returns a follower for one scrolling chat view.
// - "Pinned" means the view is at (or within NEAR px of) the bottom. It is updated from scroll events
//   (the user's), not from the live distance when content arrives, because content that arrived a moment
//   earlier may already have grown the page before its scroll-to-bottom ran.
// - Pinned: any growth of the content (new messages, live partials, tool rows, typing dots) keeps the
//   view at the bottom (a ResizeObserver catches growth that no event reports).
// - Not pinned: the exact reading position is kept. The follower remembers an anchor (the first element
//   with a data-k key that is visible at the top, and its offset) and puts it back whenever the content
//   changes height, above or below, or is rebuilt (preserve()). New content shows a floating
//   "↓ New messages" pill with an unread count; clicking it (or toBottom(), e.g. on a typed send) scrolls
//   to the bottom.
(function () {
  const NEAR = 80;
  const css = `
.follow-host { position: relative; }
.follow-pill { position: absolute; left: 50%; bottom: calc(100% + 10px); transform: translateX(-50%); z-index: 20;
  display: none; align-items: center; gap: 6px; padding: 6px 14px; border-radius: 999px; border: 1px solid var(--border, #ddd);
  background: var(--surface, #fff); color: var(--text, #222); font: 500 12.5px/1.2 inherit; cursor: pointer; white-space: nowrap;
  box-shadow: 0 4px 14px rgba(0,0,0,.12); }
.follow-pill.on { display: inline-flex; }
.follow-pill:hover { background: var(--surface-2, #f3f3f3); }
.follow-pill i { font-style: normal; min-width: 18px; padding: 1px 6px; border-radius: 999px; background: var(--accent, #c96442);
  color: var(--accent-text, #fff); font-size: 11px; text-align: center; }
.phone .follow-pill { min-height: 40px; padding: 8px 16px; font-size: 14px; }
`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  window.makeFollow = function (sc, content, opts) {
    opts = opts || {};
    const f = { pinned: true, unread: 0, anchor: null, shown: false };
    let pill = null;
    if (opts.pillHost) {
      opts.pillHost.classList.add("follow-host");
      pill = document.createElement("button");
      pill.type = "button";
      pill.className = "follow-pill";
      pill.title = "Jump to the latest message";
      pill.onclick = (e) => { e.preventDefault(); f.toBottom(); };
      opts.pillHost.appendChild(pill);
    }
    const dist = () => sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    function setTop(v) {
      const old = sc.style.scrollBehavior;
      sc.style.scrollBehavior = "auto";
      sc.scrollTop = v;
      sc.style.scrollBehavior = old;
    }
    function renderPill() {
      if (!pill) return;
      pill.classList.toggle("on", f.shown);
      pill.innerHTML = f.unread > 0
        ? `↓ New message${f.unread === 1 ? "" : "s"} <i>${f.unread > 99 ? "99+" : f.unread}</i>`
        : "↓ Jump to latest";
    }
    function clearPill() { f.unread = 0; f.shown = false; renderPill(); }
    function visible() { return sc.clientHeight > 0 && sc.offsetParent !== null; }
    // first keyed element whose bottom is below the top edge of the view
    f.capture = function () {
      if (!visible()) return;
      const top = sc.getBoundingClientRect().top;
      const els = content.querySelectorAll("[data-k]");
      // binary search on document order (tops grow down the page); hidden elements (height 0) are skipped
      let lo = 0, hi = els.length - 1, best = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        let j = mid, r = els[j].getBoundingClientRect();
        while (r.height === 0 && j < hi) { j++; r = els[j].getBoundingClientRect(); }
        if (r.height === 0) { hi = mid - 1; continue; }
        if (r.bottom > top + 1) { best = j; hi = mid - 1; } else lo = j + 1;
      }
      if (best < 0) { f.anchor = null; return; }
      const el = els[best];
      f.anchor = { k: el.dataset.k, off: el.getBoundingClientRect().top - top, top: sc.scrollTop };
    };
    f.restore = function () {
      if (f.pinned) { f.bottom(); return; }
      if (!f.anchor || !visible()) return;
      const el = content.querySelector(`[data-k="${CSS.escape(String(f.anchor.k))}"]`);
      if (!el || el.getBoundingClientRect().height === 0) { setTop(f.anchor.top); return; }
      const delta = el.getBoundingClientRect().top - sc.getBoundingClientRect().top - f.anchor.off;
      if (Math.abs(delta) >= 0.5) setTop(sc.scrollTop + delta);
      f.anchor.top = sc.scrollTop;
    };
    f.bottom = function () { if (dist() > 0.5) setTop(sc.scrollHeight); };
    // an instant jump: a smooth scroll's own scroll events would look like the user scrolling up, and
    // content arriving mid-animation would race it
    f.toBottom = function () {
      f.pinned = true;
      clearPill();
      f.bottom();
    };
    // something new arrived: n = how many new messages to count as unread (0 for live partials)
    f.added = function (n) {
      if (f.pinned) { f.bottom(); return; }
      f.unread += n || 0;
      f.shown = true;
      renderPill();
      f.restore();
    };
    // rebuild the content without moving the reading position
    f.preserve = function (fn) {
      if (!f.pinned && visible()) f.capture();
      fn();
      f.restore();
    };
    // per-chat view state (5.4: saved scroll positions)
    f.save = function () {
      if (!f.pinned && visible()) f.capture();
      return f.pinned ? { pinned: true } : { pinned: false, anchor: f.anchor, unread: f.unread };
    };
    f.load = function (st, extraUnread) {
      if (!st || st.pinned || !st.anchor) { f.toBottom(); return; }
      f.pinned = false;
      f.anchor = st.anchor;
      f.unread = (st.unread || 0) + (extraUnread || 0);
      f.shown = f.unread > 0;
      renderPill();
      f.restore();
    };
    f.reset = function () { f.anchor = null; f.toBottom(); };
    f.near = function () { return dist() <= NEAR; };

    sc.addEventListener("scroll", () => {
      f.pinned = dist() <= NEAR;
      if (f.pinned) { if (f.shown) clearPill(); return; }
      f.capture();   // O(log n) rect reads: cheap enough for every scroll event
    }, { passive: true });
    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => f.restore());
      ro.observe(content);
      ro.observe(sc);
    }
    renderPill();
    return f;
  };
})();
