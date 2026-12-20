document.addEventListener("submit", async event => {
  const form = event.target;
  if (!form.matches("[data-plan]")) return;
  event.preventDefault();
  const button = form.querySelector("button");
  const mark = button.querySelector("[data-plan-mark]");
  button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST", body: new FormData(form), headers: {"X-Afime-Fragment": "plan"},
    });
    if (!response.ok) throw new Error();
    const {status} = await response.json();
    mark.setAttribute("d", "m8.5 10 2.5 2.5 4.5-5");
    button.title = status;
  } catch {
    button.disabled = false;
    button.title = "Не удалось добавить. Повторить";
    mark.setAttribute("d", "M12 7v3m0 3v.1");
  }
  button.setAttribute("aria-label", button.title);
});
