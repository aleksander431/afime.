(() => {
  const panel = document.querySelector("[data-resume-panel]");
  const status = panel.querySelector("[data-resume-status]");
  const strip = () => panel.querySelector("#resume-strip");

  panel.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("[data-resume-action]") || !window.fetch) return;
    event.preventDefault();
    if (panel.hasAttribute("aria-busy")) return;

    if (form.querySelector("[data-clear-all]") && !confirm("Скрыть все тайтлы с главной, включая те, которые не видны? Прогресс сохранится.")) return;
    const track = strip();
    const index = track ? Array.from(track.children).indexOf(form.closest("li")) : -1;
    panel.setAttribute("aria-busy", "true");
    status.textContent = "";
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { "X-Afime-Fragment": "resume" },
      });
      if (!response.ok || response.headers.get("X-Afime-Fragment") !== "resume") {
        throw new Error("Missing resume fragment");
      }

      const template = document.createElement("template");
      template.innerHTML = await response.text();
      const updated = template.content.querySelector("[data-resume-content]");
      if (!updated) throw new Error("Invalid resume fragment");

      const left = track?.scrollLeft || 0;
      const hadFocus = form.contains(document.activeElement);
      panel.querySelector("[data-resume-content]").replaceWith(updated);
      const current = strip();
      if (current) current.scrollLeft = left;
      if (hadFocus) {
        const sibling = index < 0 ? null : current?.children[index] || current?.lastElementChild;
        const target = sibling?.querySelector(".resume-dismiss button")
          || panel.querySelector("#continue-title") || document.getElementById("home-title");
        target?.focus({ preventScroll: true });
      }
    } catch {
      status.textContent = "Не удалось убрать карточки. Повторите попытку.";
    } finally {
      panel.removeAttribute("aria-busy");
    }
  });
})();
