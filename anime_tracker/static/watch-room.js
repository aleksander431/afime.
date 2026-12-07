(() => {
  const room = document.querySelector("#watch-room");
  if (!room) return;
  const video = room.querySelector("video");
  const controls = room.querySelector("#video-controls");
  const seek = room.querySelector("#video-seek");
  const reconnect = document.querySelector("#room-reconnect");
  const status = document.querySelector("#room-status");
  const files = document.querySelector("#room-files");
  const pageMedia = Number(room.dataset.mediaRevision);
  let snapshot;
  let sampledAt = 0;
  let lastRequestedAt = 0;
  let sending = false;
  let polling = false;
  let stopped = false;
  let loadingPlayback = false;
  let autoplayBlocked = false;
  let alignedRevision;
  let nextCorrectionAt = 0;

  function position() {
    const elapsed = snapshot.paused ? 0 : (performance.now() - sampledAt) / 1000;
    return Math.min(snapshot.position + elapsed, Number.isFinite(video.duration) ? video.duration : Infinity);
  }

  function reconnectPlayback() {
    autoplayBlocked = false;
    reconnect.hidden = true;
    applyState();
  }

  function applyState() {
    if (!video || !snapshot) return;
    const target = position();
    const duration = video.duration;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const atEnd = hasDuration && target >= duration;
    const paused = snapshot.paused || atEnd;
    video.dispatchEvent(new CustomEvent("afime-controls-state", {
      detail: { paused, position: target, busy: sending },
    }));
    if (video.readyState < 1 || video.dataset.reloading) return;
    const now = performance.now();
    const newCommand = alignedRevision !== snapshot.revision;
    const canCorrect = !paused && !video.seeking && video.readyState >= 3 && now >= nextCorrectionAt;
    if (newCommand || canCorrect) {
      alignedRevision = snapshot.revision;
      if (Math.abs(video.currentTime - target) > (newCommand ? 0.2 : 1.5)) {
        video.currentTime = target;
        nextCorrectionAt = now + 4000;
      }
    }
    if (paused) {
      if (!video.paused) video.pause();
    } else if (video.paused && !loadingPlayback && !autoplayBlocked) {
      loadingPlayback = true;
      video.play().catch(error => {
        if (error.name === "NotAllowedError") {
          autoplayBlocked = true;
          reconnect.hidden = false;
        }
      }).finally(() => { loadingPlayback = false; });
    }
  }

  function acceptState(value, requestedAt) {
    if (snapshot && (value.revision < snapshot.revision
      || (value.revision === snapshot.revision && requestedAt < lastRequestedAt))) return;
    if (value.media_revision !== pageMedia) {
      stopped = true;
      location.reload();
      return;
    }
    snapshot = value;
    lastRequestedAt = requestedAt;
    sampledAt = (requestedAt + performance.now()) / 2;
    applyState();
  }

  function signedIn(response) {
    if (!response.redirected) return true;
    status.textContent = "Сессия закончилась. Обновите страницу и войдите снова.";
    stopped = true;
    return false;
  }

  async function roomRequest(url, options) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal });
      if (!signedIn(response)) return null;
      return { status: response.status, ok: response.ok, body: await response.text() };
    } finally {
      clearTimeout(timeout);
    }
  }

  async function poll() {
    if (stopped || polling || sending) return;
    polling = true;
    const requestedAt = performance.now();
    try {
      const response = await roomRequest(room.dataset.stateUrl);
      if (!response) return;
      if (!response.ok) throw new Error("Room state unavailable");
      status.textContent = "";
      acceptState(JSON.parse(response.body), requestedAt);
    } catch {
      status.textContent = "Связь с комнатой прервалась. Повторяем подключение…";
    } finally {
      polling = false;
    }
  }

  async function send(action, target) {
    if (!snapshot || stopped || sending) return;
    sending = true;
    const data = new FormData(controls);
    data.set("action", action);
    data.set("position", String(target));
    data.set("revision", String(snapshot.revision));
    const requestedAt = performance.now();
    applyState();
    try {
      const response = await roomRequest(controls.action, { method: "POST", body: data });
      if (!response) return;
      if (!response.ok && response.status !== 409) throw new Error("Playback command failed");
      acceptState(JSON.parse(response.body), requestedAt);
      status.textContent = response.status === 409 ? "Другой участник уже изменил воспроизведение." : "";
    } catch {
      status.textContent = "Не удалось отправить команду.";
    } finally {
      sending = false;
      applyState();
    }
  }

  async function loadFiles() {
    if (stopped || !files.querySelector("[data-room-pending]")) return;
    try {
      const response = await roomRequest(files.dataset.url);
      if (!response) return;
      if (!response.ok) throw new Error("Torrent metadata unavailable");
      files.innerHTML = response.body;
    } catch {
      files.textContent = "Не удалось получить список файлов. Отправьте ссылку ещё раз.";
    }
    if (files.querySelector("[data-room-pending]")) setTimeout(loadFiles, 2000);
  }

  if (video) {
    video.addEventListener("afime-toggle", () => {
      if (!snapshot) return;
      const target = position();
      const atEnd = Number.isFinite(video.duration) && target >= video.duration;
      send(snapshot.paused || atEnd ? "play" : "pause", atEnd ? 0 : target);
    });
    video.addEventListener("afime-seek-to", event => send("seek", event.detail));
    video.addEventListener("afime-seek-by", event => {
      if (!snapshot || stopped || seek.matches(":active")) return;
      const target = Math.max(0, Math.min(video.duration, position() + event.detail));
      send("seek", target);
    });
    video.addEventListener("afime-reconnect", () => {
      if (autoplayBlocked) reconnectPlayback();
    });
    reconnect.addEventListener("click", reconnectPlayback);
    video.addEventListener("emptied", () => { alignedRevision = undefined; });
    for (const event of ["loadedmetadata", "canplay", "durationchange"]) video.addEventListener(event, applyState);
  }

  poll();
  loadFiles();
  setInterval(poll, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();
