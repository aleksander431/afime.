(() => {
  const more = document.querySelector("[data-catalog-more]");
  if (!more || !window.fetch) return;
  const fragment = more.dataset.catalogMore;
  const next = more.querySelector("[data-catalog-next]");
  const grid = document.querySelector("[data-catalog-items]");
  const status = document.querySelector("[data-catalog-status]");
  const seen = new Set(Array.from(grid.children, card => card.dataset.animeId));
  let loading = false;
  let emptyBatches = 0;

  const observer = window.IntersectionObserver && new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) load();
  }, { rootMargin: "0px 0px 240px" });

  async function load() {
    if (loading || more.hidden) return;
    observer?.unobserve(more);
    loading = true;
    grid.setAttribute("aria-busy", "true");
    next.textContent = "Загружаем…";
    status.textContent = "";
    let observeAgain = false;
    try {
      const response = await fetch(next.href, { headers: { "X-Afime-Fragment": fragment } });
      if (response.redirected) {
        status.textContent = "Чтобы продолжить, обнови страницу и войди в аккаунт.";
        return;
      }
      if (!response.ok || response.headers.get("X-Afime-Fragment") !== fragment) {
        throw new Error("Catalog batch unavailable");
      }

      const template = document.createElement("template");
      template.innerHTML = await response.text();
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
        observeAgain = emptyBatches < 2;
      } else {
        if (next === document.activeElement) {
          (added[0] || grid.lastElementChild)?.querySelector("a")?.focus();
        }
        more.hidden = true;
      }
      status.textContent = template.content.querySelector("[data-catalog-warning]")?.textContent
        || (!following && !grid.children.length ? "Аниме не найдено. Измени название или фильтры." : "");
    } catch {
      next.textContent = "Повторить загрузку";
      status.textContent = "Не удалось подгрузить тайтлы.";
    } finally {
      if (next.textContent === "Загружаем…") next.textContent = "Загрузить ещё";
      grid.removeAttribute("aria-busy");
      loading = false;
      if (observeAgain) observer?.observe(more);
    }
  }

  next.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    load();
  });
  observer?.observe(more);
})();
