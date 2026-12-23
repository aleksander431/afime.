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

  const reports = document.querySelector("[data-cast-reports]");
  function renderCasts(rows) {
    if (!reports) return;
    if (!rows.length) {
      reports.textContent = "Попыток трансляции пока нет";
      return;
    }
    const opened = reports.querySelector("details[open]")?.dataset.time;
    const labels = {encoder:"Перекодирование", master:"Главный плейлист", playlist:"Плейлист дорожки", segment:"Видеоданные",
      head:"Заголовки", options:"Запрос OPTIONS", receiver:"Приёмник"};
    const results = {vaapi:"VAAPI", cpu:"CPU", busy:"Нет свободных слотов", error:"Ошибка подготовки потока", ready:"Запуск подтверждён", load_failed:"Ошибка загрузки",
      no_media_session:"Нет подтверждения", other:"Запуск прерван"};
    const quality = q => q === "original" ? "Оригинал" : q === "auto" ? "Авто" :
      q.startsWith("low") ? q.slice(3) + "p (сниженный битрейт)" : q + "p";
    const items = rows.map(row => {
      const box = document.createElement("details");
      box.dataset.time = row.at;
      box.open = opened === row.at;
      const title = document.createElement("summary");
      const last = row.steps.filter(s => s.stage === "receiver").at(-1);
      const started = last?.status === "ready" && last.quality !== row.quality
        ? " → " + quality(last.quality) : "";
      title.textContent = new Date(row.at).toLocaleString("ru") + " · " + quality(row.quality) + started +
        " · Аудио " + (row.audio.startsWith("mka-") ? row.audio : Number(row.audio) + 1) +
        " · " + (results[last?.status] || "Нет подтверждения запуска");
      const lines = row.steps.map(s => new Date(s.at).toLocaleTimeString("ru") + " · " +
        quality(s.quality) + " · " + labels[s.stage] + " · " + (results[s.status] || "HTTP " + s.status));
      const requests = row.steps.filter(s => s.stage !== "receiver");
      const recent = requests.filter(s => s.quality === (last?.quality || row.quality));
      const advice = last?.status === "ready" ? "Приёмник подтвердил запуск." :
        recent.some(s => s.status >= 500) ? "Проверьте журнал перекодирования и доступность TorrServer." :
        recent.some(s => s.status >= 400) ? "Откройте видео заново для получения новой ссылки." :
        recent.some(s => s.stage === "segment") ? "Сервер начал отдавать видео. Проверьте другую дорожку и формат." :
        recent.length ? "Проверьте доступность плейлистов и сегментов через обратный прокси." :
        "Нет запросов видео для этого режима. Проверьте доступ к домену с телевизора.";
      const text = document.createElement("div");
      text.textContent = [...lines, advice].join("\n");
      const copy = document.createElement("button");
      copy.type = "button";
      copy.textContent = "Скопировать отчёт";
      copy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(title.textContent + "\n" + text.textContent);
          copy.textContent = "Скопировано";
        } catch {
          const range = document.createRange();
          range.selectNodeContents(text);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          copy.textContent = "Скопируйте выделенный текст";
        }
      };
      box.append(title, text, copy);
      return box;
    });
    reports.replaceChildren(...items);
  }

  async function refresh() {
    if (loading || document.hidden) return;
    loading = true;
    try {
      const response = await fetch(root.dataset.history, {signal: AbortSignal.timeout(8000)});
      if (!response.ok) throw Error();
      data = await response.json();
      for (const row of data.samples) row.time = Date.parse(row.at);
      renderCasts(data.casts || []);
      render();
    } catch {
      data = null;
      if (reports) reports.textContent = "Отчёты недоступны";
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
