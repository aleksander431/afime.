const inactiveFilters = document.querySelector("[data-collapse-on-mobile]");
if (inactiveFilters && window.matchMedia("(max-width: 49rem)").matches) {
  inactiveFilters.open = false;
}

(() => {
  const panel = document.querySelector("[data-presets]");
  const form = document.getElementById("catalog-filters");
  if (!panel || !form) return;
  const key = "afime.filters." + panel.dataset.presets;
  let items;
  try { items = JSON.parse(localStorage.getItem(key) || "[]"); }
  catch { return; }
  if (!Array.isArray(items)) return;
  function draw() {
    const list = panel.querySelector("[data-saved-filters]");
    list.replaceChildren();
    for (const item of items) {
      if (typeof item?.name !== "string" || typeof item.filters !== "string") continue;
      const link = document.createElement("a");
      link.href = form.action + "?" + new URLSearchParams(item.filters);
      link.textContent = item.name;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "notice-link";
      remove.textContent = "×";
      remove.setAttribute("aria-label", "Удалить фильтр " + item.name);
      remove.onclick = () => save(items.filter(saved => saved !== item));
      const pair = document.createElement("span");
      pair.append(link, remove);
      list.append(pair);
    }
    panel.hidden = false;
  }
  function save(next) {
    try { localStorage.setItem(key, JSON.stringify(next)); }
    catch { alert("Не удалось сохранить фильтры в браузере."); return; }
    items = next;
    draw();
  }
  panel.querySelector("[data-save-filter]").onclick = () => {
    if (!form.reportValidity()) return;
    const name = prompt("Название набора фильтров на этом устройстве")?.trim();
    if (!name) return;
    const filters = new URLSearchParams(new FormData(form)).toString();
    save([...items.filter(item => item?.name !== name), {name, filters}]);
  };
  draw();
})();
