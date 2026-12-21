(() => {
  const nav = document.querySelector(".tv-nav");
  if (!nav) return;
  const root = document.documentElement;
  const key = "afime-tv";
  function activate() {
    let active = nav.hasAttribute("data-tv-start");
    try {
      if (active) sessionStorage.setItem(key, "1");
      active ||= sessionStorage.getItem(key) === "1";
    } catch {}
    root.toggleAttribute("data-tv", active);
    if (active && document.activeElement === document.body) {
      (document.querySelector("main .resume-card, main .feature-actions button, main .anime-card a")
        || nav.firstElementChild).focus({preventScroll: true});
    }
  }
  window.addEventListener("pageshow", activate);
  nav.querySelector("[data-tv-exit]").onclick = () => {
    try { sessionStorage.removeItem(key); } catch {}
  };
  document.addEventListener("keydown", event => {
    if (!root.hasAttribute("data-tv") || event.defaultPrevented || event.altKey || event.ctrlKey ||
        event.metaKey || !event.key.startsWith("Arrow")) return;
    const current = document.activeElement;
    const horizontal = ["ArrowLeft", "ArrowRight"].includes(event.key);
    if (current.matches("textarea, select, [contenteditable]") ||
        (horizontal && current.matches("input"))) return;
    const sign = ["ArrowRight", "ArrowDown"].includes(event.key) ? 1 : -1;
    const origin = current.getBoundingClientRect();
    const rowSelector = ".tv-nav, .home-resume, .home-lead, .home-section";
    const row = current.closest(rowSelector);
    const rowRect = row?.getBoundingClientRect();
    let best = null;
    let cost = Infinity;
    const scope = document.fullscreenElement || document.querySelector("dialog[open]") || document;
    for (const node of scope.querySelectorAll("a[href],button,input,select,textarea,summary,[tabindex]")) {
      if (node.tabIndex < 0 || node.matches(":disabled,.strip-arrow,.skip-link") ||
          node.closest("[inert],[hidden]") || !node.getClientRects().length ||
          getComputedStyle(node).visibility !== "visible") continue;
      const rect = node.getBoundingClientRect();
      const dx = rect.left - origin.left + (rect.width - origin.width) / 2;
      const dy = rect.top - origin.top + (rect.height - origin.height) / 2;
      const forward = sign * (horizontal ? dx : dy);
      if (forward < 2) continue;
      const cross = Math.abs(horizontal ? dy : dx);
      let score = forward + cross * 3;
      const nextRow = node.closest(rowSelector);
      if (!horizontal && row && nextRow && row !== nextRow) {
        const bounds = nextRow.getBoundingClientRect();
        const gap = sign > 0 ? bounds.top - rowRect.bottom : rowRect.top - bounds.bottom;
        if (gap < -1) continue;
        score = 500 + gap * 10 + cross + forward * .25;
      }
      if (horizontal && row && nextRow !== row) continue;
      if (score < cost) { cost = score; best = node; }
    }
    event.preventDefault();
    if (best) {
      best.focus({preventScroll: true});
      best.scrollIntoView({block: "nearest", inline: "nearest"});
    }
  }, true);
})();
