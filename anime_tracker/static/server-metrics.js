(() => {
  const panel = document.querySelector("[data-metrics]");
  if (!panel) return;
  const number = new Intl.NumberFormat("ru", {maximumFractionDigits: 1});
  function bytes(value) {
    const units = ["Б", "КиБ", "МиБ", "ГиБ", "ТиБ"];
    let i = 0;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
    return number.format(value) + " " + units[i];
  }
  let busy = false;
  async function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    let data = {};
    try {
      const response = await fetch(panel.dataset.metrics, {signal: AbortSignal.timeout(7000)});
      if (response.ok) data = await response.json();
    } catch { /* Replace stale measurements on failure. */ }
    busy = false;
    const missing = "Нет данных";
    panel.querySelector("[data-cpu]").textContent = data.cpu == null ? missing : number.format(data.cpu) + " %";
    panel.querySelector("[data-memory]").textContent = data.total ? bytes(data.used) + " из " + bytes(data.total) : missing;
    panel.querySelector("[data-download]").textContent = data.speed == null ? missing : bytes(data.speed) + "/с";
    panel.querySelector("[data-peers]").textContent = data.peers ?? missing;
  }
  refresh();
  setInterval(refresh, 10000);
  document.addEventListener("visibilitychange", refresh);
})();
