for (const panel of document.querySelectorAll("[data-inline-panel]")) {
  if (!window.fetch) break;
  const feedback = panel.querySelector("[data-inline-feedback]");
  const fragment = panel.dataset.inlinePanel;

  panel.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-inline-form]") || !("submitter" in event)) return;

    event.preventDefault();
    if (panel.hasAttribute("aria-busy")) return;

    const data = new FormData(form);
    const button = event.submitter;
    if (button?.name) data.append(button.name, button.value);

    feedback.hidden = true;
    panel.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(form.getAttribute("action"), {
        method: "POST",
        body: data,
        headers: { "X-Afime-Fragment": fragment },
      });
      if (response.redirected || response.status === 403) {
        feedback.textContent = "Обновите карточку или войдите снова, чтобы сохранить отметки.";
        feedback.hidden = false;
        return;
      }
      if (response.headers.get("X-Afime-Fragment") !== fragment) {
        throw new Error("Missing personal actions fragment");
      }

      const template = document.createElement("template");
      template.innerHTML = await response.text();
      const updated = template.content.querySelector("[data-inline-content]");
      if (!updated) throw new Error("Invalid personal actions fragment");

      const focused = panel.contains(document.activeElement) && document.activeElement.id;
      panel.querySelector("[data-inline-content]").replaceWith(updated);
      const actions = template.content.querySelector("[data-watch-actions]");
      if (actions) document.querySelector("[data-watch-actions]")?.replaceWith(actions);
      const rating = updated.querySelector("[data-score]");
      const link = document.querySelector("[data-score-link]");
      if (rating && link) link.textContent = rating.dataset.score ? "Моя оценка · " + rating.dataset.score : "Оценить";
      if (focused) {
        const target = document.getElementById(focused) || panel.querySelector("[data-inline-fallback]");
        const menu = target?.closest("details:not([open])");
        (menu?.querySelector("summary") || target)?.focus({ preventScroll: true });
      }
    } catch {
      feedback.textContent = "Не удалось сохранить отметку. Попробуйте ещё раз.";
      feedback.hidden = false;
    } finally {
      panel.removeAttribute("aria-busy");
    }
  });
}
