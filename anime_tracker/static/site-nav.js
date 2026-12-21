(() => {
  const menu = document.querySelector("[data-site-more]");
  if (!menu) return;
  document.addEventListener("click", event => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  menu.addEventListener("keydown", event => {
    if (menu.open && event.key === "Escape") {
      menu.open = false;
      menu.querySelector("summary").focus();
      event.preventDefault();
    }
  });
})();

(() => {
  const button = document.querySelector(".search-toggle");
  if (!button) return;
  const search = document.getElementById("global-search");
  const field = search.querySelector("input");
  function expand(open) {
    button.setAttribute("aria-expanded", String(open));
    if (open) field.focus();
  }
  button.onclick = () => expand(button.getAttribute("aria-expanded") !== "true");
  document.addEventListener("click", e => {
    if (!search.contains(e.target) && !button.contains(e.target)) expand(false);
  });
  search.addEventListener("keydown", e => {
    if (e.key === "Escape" && button.offsetWidth) {
      expand(false);
      button.focus();
    }
  });
})();

(() => {
  const bell = document.querySelector("[data-notice-bell]");
  const dialog = document.getElementById("notice-preview");
  if (!bell || !dialog?.showModal || bell.hasAttribute("aria-current")) return;
  const content = dialog.querySelector("[data-notice-content]");
  bell.setAttribute("aria-haspopup", "dialog");
  dialog.querySelector("button").onclick = () => dialog.close();
  dialog.onclick = event => {
    const r = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientY < r.top || event.clientY > r.bottom ||
        event.clientX < r.left || event.clientX > r.right)) dialog.close();
  };
  let controller;
  dialog.onclose = () => controller?.abort();
  bell.onclick = async event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    controller?.abort();
    controller = new AbortController();
    const {signal} = controller;
    content.textContent = "Загружаем…";
    dialog.showModal();
    try {
      const response = await fetch(bell.href, {headers: {"X-Afime-Fragment":"notice-preview"}, signal});
      if (!response.ok || response.redirected) throw new Error();
      content.innerHTML = await response.text();
    } catch {
      if (!signal.aborted) content.textContent = "Не удалось загрузить уведомления.";
    }
  };
})();
