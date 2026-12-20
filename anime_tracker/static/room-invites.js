(() => {
  const dialog = document.querySelector(".room-invites");
  const form = dialog.querySelector("form");
  const status = form.querySelector("[role=status]");
  const list = form.querySelector("[data-invites]");
  const { duration, unit } = form.elements;
  function updateLinks() {
    for (const time of list.querySelectorAll("time")) {
      const date = new Date(time.dateTime);
      time.textContent = date.toLocaleString("ru", {dateStyle: "short", timeStyle: "short"});
      if (date.getTime() <= Date.now()) time.closest(".room-invite").remove();
    }
    if (!list.children.length) list.textContent = "Активных ссылок нет";
  }
  document.querySelector("[data-invite-open]").onclick = () => {
    updateLinks();
    status.textContent = "";
    dialog.showModal();
  };
  dialog.querySelector("[data-invite-close]").onclick = () => dialog.close();
  unit.onchange = () => { duration.max = String(10080 / Number(unit.value)); };
  list.onclick = async event => {
    const button = event.target.closest("[data-copy-invite]");
    if (!button) return;
    const field = button.closest(".room-invite").querySelector("input");
    try {
      await navigator.clipboard.writeText(field.value);
      status.textContent = "Ссылка скопирована";
    } catch {
      field.select();
      status.textContent = "Скопируйте выделенную ссылку";
    }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const data = new FormData(form, event.submitter);
    data.set("minutes", String(Number(duration.value) * Number(unit.value)));
    if (form.inert) return;
    form.inert = true;
    try {
      const response = await fetch(form.action, {method: "POST", body: data, signal: AbortSignal.timeout(10000)});
      if (!response.ok || response.redirected) throw new Error();
      list.innerHTML = await response.text();
      updateLinks();
      status.textContent = data.has("revoke") ? "Ссылка отозвана" : "Ссылка создана";
    } catch {
      status.textContent = "Не удалось обновить ссылки. Обновите страницу и попробуйте снова.";
    } finally {
      form.inert = false;
    }
  };
})();
