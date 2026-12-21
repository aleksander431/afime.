(() => {
  const root = document.querySelector("[data-list-actions]");
  if (!root) return;
  const view = document.querySelector("[data-view-mode]");
  if (view) {
    function mode(compact) {
      view.setAttribute("aria-pressed", String(compact));
      root.classList.toggle("compact-list", compact);
    }
    try { mode(localStorage.getItem("afime.rows") === "1"); } catch {}
    view.onclick = () => {
      const compact = !root.classList.contains("compact-list");
      mode(compact);
      try { localStorage.setItem("afime.rows", compact ? "1" : "0"); } catch {}
    };
    root.addEventListener("change", event => {
      if (event.target.matches(".quick-status select")) event.target.form.classList.add("changed");
    });
  }
  const grid = root.querySelector("[data-catalog-items]");
  const empty = root.querySelector("[data-list-empty]");
  const dialog = root.querySelector("[data-list-dialog]");
  const feedback = root.querySelector("[data-list-feedback]");
  const undoButton = feedback.querySelector("[data-list-undo]");
  let undo;
  let confirmLink;
  let pending = false;
  let feedbackTimer;

  const compact = window.matchMedia("(max-width: 49rem)");
  const filters = root.querySelector("[data-collapse-library]");
  const tabs = document.querySelector(".library-sidebar");
  if (compact.matches) {
    if (filters) filters.open = false;
    const selected = tabs?.querySelector("[aria-current]");
    if (selected) tabs.scrollLeft += Math.max(0, selected.getBoundingClientRect().right - tabs.getBoundingClientRect().right + 8);
  }

  function hideFeedback() {
    clearTimeout(feedbackTimer);
    feedback.hidden = true;
    undo = undefined;
  }

  function announce(message) {
    clearTimeout(feedbackTimer);
    feedback.hidden = false;
    undoButton.hidden = !undo;
    feedback.querySelector("[role=status]").textContent = message;
    if (!undo) {
      feedbackTimer = setTimeout(() => {
        if (!feedback.contains(document.activeElement)) hideFeedback();
      }, 6000);
    }
  }

  function beginEdit() {
    pending = true;
    if (!grid) return;
    grid.dataset.listPending = "true";
    grid.dispatchEvent(new Event("afime-list-start"));
  }

  function finishEdit() {
    pending = false;
    if (!grid) return;
    delete grid.dataset.listPending;
    grid.dispatchEvent(new Event("afime-list-finish"));
    const more = root.querySelector("[data-catalog-more]:not([hidden])");
    if (empty) empty.hidden = Boolean(grid.children.length || more);
  }

  async function post(url, data) {
    const response = await fetch(url, { method: "POST", body: data, headers: { "X-Afime-Fragment": "list-action" } });
    if (!response.ok || response.redirected) throw new Error("List action failed");
    return response;
  }

  function keepPlace(anchor, change) {
    const before = anchor?.getBoundingClientRect().top;
    change();
    if (before !== undefined && anchor.isConnected) window.scrollBy(0, anchor.getBoundingClientRect().top - before);
  }

  function showRead(form, count, focused) {
    const all = form.dataset.listAction === "read-all";
    const title = (form.closest(".notification") || root).querySelector('form:not([data-list-action]) button');
    const readForms = all ? root.querySelectorAll('[data-list-action="read"]') : [form];
    for (const readForm of readForms) {
      const notice = readForm.closest(".notification");
      notice.classList.add("notification-read");
      const label = document.createElement("span");
      label.className = "notification-read-label";
      label.textContent = "Прочитано";
      readForm.replaceWith(label);
    }
    const bell = document.querySelector("[data-notice-bell]");
    const badge = bell.querySelector(".notice-count");
    if (badge) {
      badge.hidden = count === 0;
      badge.textContent = count > 99 ? "99+" : String(count);
    }
    bell.setAttribute("aria-label", count ? `Уведомления, непрочитанных ${count}` : "Уведомления");
    const markAll = root.querySelector('[data-list-action="read-all"]');
    if (markAll) markAll.hidden = count === 0;
    if (focused) title?.focus({ preventScroll: true });
  }

  root.addEventListener("click", event => {
    const link = event.target.closest("[data-list-remove]");
    if (!link || !dialog?.showModal || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || pending) return;
    event.preventDefault();
    confirmLink = link;
    dialog.querySelector("[data-dialog-title]").textContent = link.closest("li").querySelector("h2").textContent;
    dialog.querySelector("form").action = link.href;
    dialog.showModal();
  });
  dialog?.querySelector("[data-dialog-cancel]").addEventListener("click", () => dialog.close());

  root.addEventListener("submit", async event => {
    const form = event.target.closest("form[data-list-action]");
    if (!form) return;
    event.preventDefault();
    if (pending) return;
    const { listAction: action } = form.dataset;
    const inDialog = dialog?.contains(form);
    const card = (inDialog ? confirmLink : form).closest("[data-anime-id]");
    const data = new FormData(form);
    const button = event.submitter;
    const focused = inDialog || form.contains(document.activeElement);
    if (button?.name) data.set(button.name, button.value);
    beginEdit();
    if (button) button.disabled = true;
    try {
      const response = await post(form.action, data);
      if (action === "read" || action === "read-all") {
        const { unread_count: count } = await response.json();
        const anchor = form.closest(".notification") || root.querySelector(".notification");
        keepPlace(anchor, () => showRead(form, count, focused));
        announce(action === "read-all" ? "Все уведомления прочитаны" : "Уведомление прочитано");
      } else {
        if (response.status !== 204) throw new Error("Unexpected response");
        if (inDialog) dialog.close();
        const next = card.nextElementSibling;
        const previous = card.previousElementSibling;
        if (tabs && action === "remove") {
          const bookmark = data.get("action") === "bookmark";
          for (const tab of tabs.querySelectorAll("a")) {
            const key = new URL(tab.href).searchParams.get("tab");
            const count = tab.querySelector("[data-count]");
            if (count && (bookmark ? key === "bookmarks" : key === "all" || key === card.dataset.status)) {
              count.textContent = Math.max(0, Number(count.textContent) - 1);
            }
          }
        }
        keepPlace(next || previous, () => card.remove());
        if (action === "unsubscribe") {
          undo = { card, next, previous, url: form.action, data };
        } else {
          undo = undefined;
        }
        announce(action === "unsubscribe" ? "Подписка удалена" : "Карточка убрана");
        if (focused) {
          const target = (next || previous)?.querySelector("a") || (undo ? undoButton : feedback.querySelector("[data-list-close]"));
          target.focus({ preventScroll: true });
        }
      }
    } catch {
      if (inDialog) dialog.close();
      announce("Не удалось сохранить изменение. Попробуйте ещё раз.");
    } finally {
      if (button) button.disabled = false;
      finishEdit();
    }
  });

  undoButton.addEventListener("click", async () => {
    if (pending || !undo) return;
    const { card, next, previous, url, data } = undo;
    data.set("follow", "undo");
    beginEdit();
    try {
      const response = await post(url, data);
      if (response.status !== 204) throw new Error("Undo failed");
      const before = next?.isConnected ? next : previous?.isConnected ? previous.nextElementSibling : grid.firstElementChild;
      keepPlace(before || previous, () => grid.insertBefore(card, before || null));
      undo = undefined;
      announce("Подписка восстановлена");
      card.querySelector("a")?.focus({ preventScroll: true });
    } catch {
      announce("Не удалось восстановить подписку.");
    } finally {
      finishEdit();
    }
  });

  feedback.querySelector("[data-list-close]").addEventListener("click", hideFeedback);
})();
