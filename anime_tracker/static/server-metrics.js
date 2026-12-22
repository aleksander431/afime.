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
    const watching = document.querySelector("[data-watching]");
    watching.textContent = data.watching ? (data.watching.length ? "" : "Сейчас никто не смотрит") : missing;
    for (const row of data.watching || []) {
      const line = document.createElement("div");
      const time = Math.floor(row.position / 60) + ":" + String(row.position % 60).padStart(2, "0");
      const quality = row.quality === "auto" ? "Авто" : row.quality ? row.quality + "p" : "Оригинал";
      for (const [label, value] of [["Зритель", row.user], ["Видео", row.title],
        ["Позиция", time], ["Режим", row.cast ? "Google Cast" : quality],
        ["Видео · буфер · остановки", row.cast || row.buffer == null ? "Нет данных" :
          (row.height ? row.height + "p" : "—") + " · " + row.buffer + " с · " + row.stalls]]) {
        const field = document.createElement("span");
        const caption = document.createElement("small");
        caption.textContent = label;
        field.append(caption, value);
        line.append(field);
      }
      watching.append(line);
    }
    const stats = data.transcode;
    const segments = stats?.segments;
    panel.querySelector("[data-segment-cache]").textContent = segments
      ? (segments.limit ? bytes(segments.bytes) + " из " + bytes(segments.limit) : "Выключен") : missing;
    panel.querySelector("[data-segment-counts]").textContent = segments
      ? "Из кеша " + segments.hits + " · объединено " + segments.joined +
        " · новых " + segments.misses + " · ошибок " + segments.failures : missing;
    panel.querySelector("[data-encoder]").textContent = stats
      ? (stats.vaapi ? "VAAPI" : "CPU") + (stats.busy == null ? "" : " · GPU " + stats.busy + "%")
        + " · лимит " + stats.limit : missing;
    panel.querySelector("[data-streams]").textContent = stats?.sessions.map(s =>
      (s.gpu ? "GPU" : "CPU") + " · " + s.height + "p · " +
      (s.input ? number.format(s.input / 1e6) : "?") + " → " +
      (s.output ? number.format(s.output / 1e6) + " Мбит/с · " + s.speed + "×" : "подготовка")
    ).join(" / ") || (stats ? "Нет" : missing);
    panel.querySelector("[data-peers]").textContent = data.peers ?? missing;
  }
  refresh();
  setInterval(refresh, 10000);
  document.addEventListener("visibilitychange", refresh);
})();
