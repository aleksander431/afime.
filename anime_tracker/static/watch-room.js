(() => {
  const room = document.querySelector("#watch-room");
  if (!room) return;
  const video = room.querySelector("video");
  const screen = room.querySelector(".watch-screen");
  const controls = document.querySelector("#room-controls");
  const toggle = document.querySelector("#room-toggle");
  const sound = document.querySelector("#room-sound");
  const fullscreen = document.querySelector("#room-fullscreen");
  const seek = document.querySelector("#room-seek");
  const clock = document.querySelector("#room-time");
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
  let dragging = false;
  let loadingPlayback = false;
  let autoplayBlocked = false;
  let alignedRevision;
  let nextCorrectionAt = 0;

  function position() {
    const elapsed = snapshot.paused ? 0 : (performance.now() - sampledAt) / 1000;
    return Math.min(snapshot.position + elapsed, Number.isFinite(video.duration) ? video.duration : Infinity);
  }

  function timeLabel(value) {
    const seconds = Math.max(0, Math.floor(value));
    const minutes = Math.floor(seconds / 60);
    return `${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  }

  function applyState() {
    if (!video || !snapshot) return;
    const target = position();
    const duration = video.duration;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const atEnd = hasDuration && target >= duration;
    const paused = snapshot.paused || atEnd;
    toggle.textContent = paused ? "Воспроизвести" : "Пауза";
    toggle.disabled = sending || video.readyState < 1;
    seek.disabled = sending || !hasDuration;
    if (hasDuration) seek.max = String(duration);
    if (!dragging && !sending) seek.value = String(target);
    clock.textContent = timeLabel(dragging ? Number(seek.value) : target)
      + (hasDuration ? ` / ${timeLabel(duration)}` : "");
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
    toggle.addEventListener("click", () => {
      if (!snapshot) return;
      const target = position();
      const atEnd = Number.isFinite(video.duration) && target >= video.duration;
      send(snapshot.paused || atEnd ? "play" : "pause", atEnd ? 0 : target);
    });
    seek.addEventListener("pointerdown", () => { dragging = true; });
    seek.addEventListener("pointerup", () => { dragging = false; });
    seek.addEventListener("pointercancel", () => { dragging = false; });
    seek.addEventListener("input", () => {
      clock.textContent = `${timeLabel(Number(seek.value))} / ${timeLabel(video.duration)}`;
    });
    seek.addEventListener("change", () => {
      dragging = false;
      send("seek", Number(seek.value));
    });
    video.addEventListener("afime-seek-by", event => {
      if (!snapshot || stopped || dragging) return;
      const target = Math.max(0, Math.min(video.duration, position() + event.detail));
      send("seek", target);
    });
    sound.addEventListener("click", () => {
      video.muted = !video.muted;
      sound.textContent = video.muted ? "Включить звук" : "Выключить звук";
      if (!video.muted) {
        autoplayBlocked = false;
        reconnect.hidden = true;
        applyState();
      }
    });
    reconnect.addEventListener("click", () => {
      autoplayBlocked = false;
      reconnect.hidden = true;
      applyState();
    });
    fullscreen.hidden = !((document.fullscreenEnabled && screen.requestFullscreen) || video.webkitEnterFullscreen);
    fullscreen.addEventListener("click", () => {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      else if (document.fullscreenEnabled && screen.requestFullscreen) screen.requestFullscreen().catch(() => {});
      else video.webkitEnterFullscreen?.();
    });
    document.addEventListener("fullscreenchange", () => {
      fullscreen.textContent = document.fullscreenElement ? "Выйти из полноэкранного режима" : "На весь экран";
    });
    video.addEventListener("emptied", () => { alignedRevision = undefined; });
    for (const event of ["loadedmetadata", "canplay", "durationchange"]) video.addEventListener(event, applyState);
  }

  poll();
  loadFiles();
  setInterval(poll, 1000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();
