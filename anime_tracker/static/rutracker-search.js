(() => {
  const form = document.getElementById("tracker-search");
  if (!form) return;
  const button = form.querySelector("button");
  const status = form.querySelector('[role="status"]');
  const reset = () => {
    button.disabled = false;
    status.textContent = "";
  };
  form.addEventListener("submit", event => {
    if (button.disabled) return event.preventDefault();
    button.disabled = true;
    status.textContent = "Ищем на RuTracker… Это может занять до 45 секунд.";
  });
  window.addEventListener("pageshow", reset);
  window.addEventListener("keydown", event => {
    if (event.key === "Escape") reset();
  });
  form.addEventListener("input", reset);
})();
