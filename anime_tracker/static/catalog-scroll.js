(() => {
  const more = document.querySelector("[data-catalog-more]");
  if (!more || !window.fetch) return;
  const fragment = more.dataset.catalogMore;
  const next = more.querySelector("[data-catalog-next]");
  const grid = document.querySelector("[data-catalog-items]");
  const status = document.querySelector("[data-catalog-status]");
  const seen = new Set(Array.from(grid.children, card => card.dataset.animeId));
  let loading = false;
  const fill = grid.hasAttribute("data-fill-catalog");
  let emptyBatches = 0;
  let edit = 0;

  const observer = window.IntersectionObserver && new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) load();
  }, { rootMargin: "0px 0px 240px" });

  async function fetchPage(started) {
    const headers = { "X-Afime-Fragment": fragment };
    if (grid.dataset.listStart !== undefined) {
      headers["X-Afime-List-Offset"] = String(Number(grid.dataset.listStart) + grid.children.length);
    }
    const response = await fetch(next.href, { headers });
    if (started !== edit) return;
    if (response.redirected) {
      status.textContent = "Чтобы продолжить, обнови страницу и войди в аккаунт.";
      return;
    }
    if (!response.ok || response.headers.get("X-Afime-Fragment") !== fragment) {
      throw new Error("Catalog batch unavailable");
    }

    const template = document.createElement("template");
    template.innerHTML = await response.text();
    if (started !== edit) return;
    const items = template.content.querySelector("[data-catalog-items]");
    if (!items) throw new Error("Missing catalog titles");

    const added = [];
    for (const card of items.children) {
      const id = card.dataset.animeId;
      if (id && !seen.has(id)) {
        seen.add(id);
        added.push(card);
      }
    }
    grid.append(...added);
    emptyBatches = added.length ? 0 : emptyBatches + 1;
    const following = template.content.querySelector("[data-catalog-next]");
    if (following) {
      next.setAttribute("href", following.getAttribute("href"));
    } else {
      if (next === document.activeElement) {
        (added[0] || grid.lastElementChild)?.querySelector("a")?.focus();
      }
      more.hidden = true;
    }
    status.textContent = template.content.querySelector("[data-catalog-warning]")?.textContent
      || (!following && !grid.children.length ? "Аниме не найдено. Измени название или фильтры." : "");
    return following && !status.textContent;
  }

  async function load() {
    if (loading || more.hidden || grid.dataset.listPending) return;
    const started = edit;
    const target = grid.children.length < 12 ? 12 : grid.children.length + 12;
    observer?.unobserve(more);
    loading = true;
    grid.setAttribute("aria-busy", "true");
    next.textContent = "Загружаем…";
    status.textContent = "";
    let observeAgain = false;
    try {
      // Limit each refill, even for a combination that matches nothing.
      for (let page = 0; page < 6; page++) {
        if (started !== edit || !await fetchPage(started)) return;
        if (!fill || grid.children.length >= target) {
          observeAgain = fill || emptyBatches < 2;
          return;
        }
        if (page < 5) await new Promise(resolve => setTimeout(resolve, 600));
      }
      status.textContent = "Совпадений пока мало. Нажмите «Загрузить ещё», чтобы продолжить поиск.";
    } catch {
      if (started !== edit) return;
      next.textContent = "Повторить загрузку";
      status.textContent = "Не удалось подгрузить тайтлы.";
    } finally {
      if (next.textContent === "Загружаем…") next.textContent = "Загрузить ещё";
      grid.removeAttribute("aria-busy");
      loading = false;
      if (!grid.dataset.listPending && !more.hidden && (observeAgain || started !== edit)) observer?.observe(more);
    }
  }

  next.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    load();
  });
  grid.addEventListener("afime-list-start", () => { edit++; });
  grid.addEventListener("afime-list-finish", () => {
    if (!loading && !more.hidden) observer?.observe(more);
  });
  if (fill && grid.children.length < 12) load();
  else observer?.observe(more);
})();
