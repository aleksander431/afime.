(() => {
  const form = document.querySelector("[data-search-suggestions]");
  if (!form || !window.fetch || !window.AbortController) return;

  const field = form.elements.q;
  const popup = form.querySelector("[data-search-popup]");
  const list = form.querySelector("#site-search-results");
  const status = form.querySelector("[data-search-status]");
  const more = form.querySelector("[data-search-all]");
  const suggestionsUrl = new URL(form.dataset.searchSuggestions, location.href);
  let timer;
  let controller;
  let options = [];
  let selected = -1;

  field.setAttribute("role", "combobox");
  field.setAttribute("aria-autocomplete", "list");
  field.setAttribute("aria-controls", list.id);
  field.setAttribute("aria-expanded", "false");

  function cancel() {
    clearTimeout(timer);
    controller?.abort();
    controller = undefined;
    field.removeAttribute("aria-activedescendant");
    selected = -1;
    options = [];
    list.replaceChildren();
  }

  function close() {
    cancel();
    popup.hidden = true;
    field.setAttribute("aria-expanded", "false");
  }

  async function load(query) {
    const pending = new AbortController();
    controller = pending;
    suggestionsUrl.searchParams.set("q", query);
    try {
      const response = await fetch(suggestionsUrl, { signal: pending.signal });
      if (!response.ok || response.headers.get("X-Afime-Fragment") !== "search") {
        throw new Error("Suggestions unavailable");
      }
      const template = document.createElement("template");
      template.innerHTML = await response.text();
      if (controller !== pending) return;

      const items = template.content.querySelector("[data-search-options]");
      if (!items) throw new Error("Missing suggestions");
      list.replaceChildren(...items.children);
      options = Array.from(list.querySelectorAll('[role="option"]'));
      status.textContent = template.content.querySelector("[data-search-message]")?.textContent || "";
    } catch {
      if (controller === pending) status.textContent = "Не удалось загрузить подсказки.";
    } finally {
      if (controller === pending) controller = undefined;
    }
  }

  function show() {
    const query = field.value.trim().replace(/\s+/g, " ");
    if (Array.from(query).length < 2) {
      close();
      return;
    }

    cancel();
    const all = new URL(form.action);
    all.searchParams.set("q", query);
    more.href = all;
    popup.hidden = false;
    field.setAttribute("aria-expanded", "true");
    status.textContent = "Ищем аниме…";
    timer = setTimeout(() => load(query), 350);
  }

  field.addEventListener("input", event => {
    if (!event.isComposing) show();
  });
  field.addEventListener("compositionend", show);
  field.addEventListener("focus", () => { if (popup.hidden) show(); });

  form.addEventListener("keydown", event => {
    if (event.isComposing || popup.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    if (event.target !== field || !options.length) return;
    if (event.key === "Enter" && selected >= 0) {
      event.preventDefault();
      options[selected].click();
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    options[selected]?.setAttribute("aria-selected", "false");
    if (event.key === "ArrowDown") {
      selected = (selected + 1) % options.length;
    } else {
      selected = selected <= 0 ? options.length - 1 : selected - 1;
    }
    const option = options[selected];
    option.setAttribute("aria-selected", "true");
    field.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  });

  form.addEventListener("focusout", event => {
    if (!form.contains(event.relatedTarget)) close();
  });
  document.addEventListener("pointerdown", event => {
    if (!popup.hidden && !form.contains(event.target)) close();
  });
})();
