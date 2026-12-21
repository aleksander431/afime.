(() => {
  const root = document.documentElement;
  const script = document.currentScript;
  if (script.hasAttribute("data-tv-session")) {
    let tv = script.hasAttribute("data-tv-start");
    try { tv ||= sessionStorage.getItem("afime-tv") === "1"; } catch {}
    root.toggleAttribute("data-tv", tv);
  }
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
