(() => {
  const panel = document.querySelector("[data-presence]");
  const form = document.querySelector("[data-cast-source]");
  if (!panel || !form) return;
  const video = panel.parentElement.querySelector("video");
  const player = window.afimePlayer;
  const {signal} = player;
  const output = () => video.afimeCast || video;
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    n => n.toString(16).padStart(2, "0")).join("");
  const {episode, presence} = panel.dataset;
  function post(url, values, stop = false) {
    const body = new URLSearchParams({episode, ...values});
    return fetch(url, {method: "POST", body, keepalive: stop, signal: stop ? undefined : signal,
      headers: {"X-CSRFToken": form.elements.csrfmiddlewaretoken.value}});
  }

  let stalls = 0;
  let started = false;
  video.addEventListener("playing", () => { started = true; }, {signal});
  video.addEventListener("waiting", () => {
    if (started && !video.paused && !video.seeking && !video.afimeCast) stalls++;
    started = false;
  }, {signal});
  video.addEventListener("error", () => {
    const issue = {2:"network", 3:"decode", 4:"format"}[video.error?.code];
    if (issue && !video.afimeCast && !video.dataset.reloading) {
      post(presence, {id, token: form.elements.token.value, issue}).catch(() => {});
    }
  }, {signal});
  function bufferAhead() {
    const ranges = video.buffered;
    const t = video.currentTime;
    for (let i = 0; i < ranges.length; i++) {
      if (ranges.start(i) <= t && ranges.end(i) >= t) return Math.floor(ranges.end(i) - t);
    }
    return 0;
  }
  let live = false;
  let last = 0;
  function report(stop = false) {
    const target = output();
    if (stop || target.paused || target.ended) {
      if (live) post(presence, {id, stop: "1"}, true).catch(() => {});
      live = false;
      return;
    }
    if (live && Date.now() - last < 15000) return;
    live = true;
    last = Date.now();
    post(presence, {id, token: form.elements.token.value, room: form.elements.room?.value || "",
      buffer: bufferAhead(), stalls, height: video.videoHeight,
      position: Math.floor(target.currentTime || 0), quality: video.dataset.quality || "",
      cast: video.afimeCast ? "1" : ""}).catch(() => {});
  }
  const timer = setInterval(() => report(), 15000);
  for (const event of ["playing", "pause", "ended", "afime-cast-update"]) {
    video.addEventListener(event, () => report(), {signal});
  }
  window.addEventListener("pagehide", () => report(true), {signal});
  signal.addEventListener("abort", () => { clearInterval(timer); report(true); }, {once:true});
  report();

  const button = panel.parentElement.querySelector("[data-opening]");
  if (!button) return;
  const auto = document.querySelector("[data-auto-opening]");
  const hint = document.querySelector("#opening-hint");
  auto.checked = player.preference("auto-opening") === true;
  let marker;
  let requested = 0;
  let skipped = false;
  function skip() {
    if (!marker) return;
    skipped = true;
    button.hidden = true;
    output().currentTime = marker.end;
  }
  button.onclick = skip;
  function update() {
    const target = output();
    const duration = Math.round(video.duration);
    if (duration > 0 && Number.isFinite(duration) && duration !== requested && !video.dataset.reloading) {
      requested = duration;
      marker = undefined;
      hint.textContent = "Ищем таймкоды для этой серии…";
      post(button.dataset.opening, {duration}).then(r => r.ok ? r.json() : {})
        .catch(() => ({}))
        .then(data => {
          if (signal.aborted || requested !== duration) return;
          if (!(data.end > data.start)) {
            hint.textContent = "Таймкоды недоступны. В этой серии автопропуск не сработает.";
            return;
          }
          marker = data;
          const stamp = t => Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");
          hint.textContent = "В этой серии с " + stamp(data.start) + " до " + stamp(data.end);
          update();
        });
    }
    button.hidden = !marker || !(target.currentTime >= marker.start && target.currentTime < marker.end);
    if (!button.hidden && auto.checked && !skipped && !target.paused && !target.seeking) skip();
  }
  auto.onchange = () => { player.preference("auto-opening", auto.checked); update(); };
  for (const event of ["durationchange", "timeupdate", "playing", "afime-cast-update"]) {
    video.addEventListener(event, update, {signal});
  }
  update();
})();
