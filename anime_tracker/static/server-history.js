(() => {
  const root = document.querySelector("[data-history]");
  if (!root) return;
  const period = root.querySelector("select");
  const charts = root.querySelector("[data-charts]");
  const events = root.querySelector("[data-events]");
  const status = root.querySelector("[role=status]");
  const clock = ms => new Date(ms).toLocaleTimeString("ru", {hour:"2-digit", minute:"2-digit"});
  let data, loading = false;

  function render() {
    if (!data) return;
    const end = Date.parse(data.now);
    const span = Number(period.value) * 3600000;
    const start = end - span;
    const rows = data.samples.filter(row => row.time >= start && row.time <= end);
    charts.replaceChildren();
    events.replaceChildren();
    status.textContent = rows.length ? clock(start) + " — " + clock(end) + " · по минутам" : "Пока нет замеров";
    if (!rows.length) return;
    for (const [key, name] of [["cpu","CPU"], ["ram","Память"], ["gpu","GPU"], ["viewers","Просмотры"]]) {
      const values = rows.map(row => row[key]).filter(Number.isFinite);
      const box = document.createElement("div");
      charts.append(box);
      const unit = key === "viewers" ? "" : "%";
      const max = Math.max(...values);
      const scale = unit ? 100 : Math.max(1, max);
      box.textContent = name + (values.length ? " · пик " + max + unit : " · нет данных");
      if (!values.length) continue;
      const ns = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(ns, "svg");
      svg.setAttribute("viewBox", "0 0 300 80");
      svg.setAttribute("preserveAspectRatio", "none");
      svg.setAttribute("aria-hidden", "true");
      const path = document.createElementNS(ns, "path");
      let line = "", prev = 0;
      for (const row of rows) {
        if (row[key] == null) { prev = 0; continue; }
        const x = 1 + (row.time - start) * 298 / span;
        const y = 78 - row[key] * 76 / scale;
        line += (row.time - prev > 90000 ? "M" : "L") + x + " " + y + "h0";
        prev = row.time;
      }
      path.setAttribute("d", line);
      svg.append(path);
      box.append(svg);
    }
    for (const row of rows.reverse()) {
      for (const [code, count] of Object.entries(row.issues)) {
        const line = document.createElement("div");
        line.textContent = clock(row.time) + " · " + data.messages[code] + " × " + count;
        events.append(line);
      }
    }
    if (!events.childElementCount) events.textContent = "За период ошибок не зарегистрировано";
  }

  async function refresh() {
    if (loading || document.hidden) return;
    loading = true;
    try {
      const response = await fetch(root.dataset.history, {signal: AbortSignal.timeout(8000)});
      if (!response.ok) throw Error();
      data = await response.json();
      for (const row of data.samples) row.time = Date.parse(row.at);
      render();
    } catch {
      data = null;
      charts.replaceChildren();
      events.replaceChildren();
      status.textContent = "История недоступна";
    } finally { loading = false; }
  }
  period.onchange = render;
  document.addEventListener("visibilitychange", refresh);
  setInterval(refresh, 60000);
  refresh();
})();
