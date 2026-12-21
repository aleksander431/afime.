(() => {
  const root = document.documentElement;
  for (const name of ["accent", "black", "dense"]) {
    try { root.dataset[name] = localStorage.getItem("afime." + name) || ""; } catch {}
  }
  document.addEventListener("DOMContentLoaded", () => {
    for (const field of document.querySelectorAll("[data-look]")) {
      const key = field.dataset.look;
      if (field.type === "checkbox") field.checked = root.dataset[key] === "1";
      else field.value = root.dataset[key] || "mint";
      field.onchange = () => {
        root.dataset[key] = field.type === "checkbox" ? String(Number(field.checked)) : field.value;
        try { localStorage.setItem("afime." + key, root.dataset[key]); } catch {}
      };
    }
  });
})();
