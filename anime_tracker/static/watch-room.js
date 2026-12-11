(() => {
  const room = document.querySelector("#watch-room");
  if (!room) return;
  const status = document.querySelector("#room-status");
  const files = document.querySelector("#room-files");
  const presence = document.querySelector("#room-presence");
  const participants = presence.querySelector("ul");
  const presenceStatus = presence.querySelector("span");
  const csrfToken = room.querySelector(".room-source [name=csrfmiddlewaretoken]").value;
  const player = window.afimePlayer;
  let video;
  let controls;
  let seek;
  let reconnect;
  let pageMedia = Number(room.dataset.mediaRevision);
  let snapshot;
  let sampledAt = 0;
  let lastRequestedAt = 0;
  let sending = false;
  let selecting = false;
  let switching = false;
  let polling = false;
  let visit;
  let pollingVisit;
  let renderedParticipants;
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
      detail: {
        paused, position: target, busy: sending,
        atEnd, hasNext: Boolean(files.querySelector("[name=next]")),
        autoNext: snapshot.auto_next, autoAllowed: !snapshot.paused,
        nextCancelled: snapshot.next_cancelled,
      },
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

  async function acceptState(value, requestedAt) {
    if (switching) return;
    if (snapshot && (value.revision < snapshot.revision
      || (value.revision === snapshot.revision && requestedAt < lastRequestedAt))) return;
    if (value.media_revision !== pageMedia) {
      if (!video || !value.media_revision) {
        stopped = true;
        location.reload();
        return;
      }
      switching = true;
      player.message("Открываем видео комнаты…");
      try {
        const response = await fetch(location.href, { signal: AbortSignal.timeout(8000) });
        const page = await player.openResponse(response, { keepRoom: true });
        if (!page) return;
        pageMedia = Number(page.querySelector("#watch-room").dataset.mediaRevision);
        room.dataset.mediaRevision = String(pageMedia);
        const magnet = room.querySelector("#room-magnet");
        if (magnet.value === magnet.defaultValue) {
          magnet.defaultValue = page.querySelector("#room-magnet").defaultValue;
          magnet.value = magnet.defaultValue;
        }
        snapshot = undefined;
        bindVideo();
        files.replaceChildren(...page.querySelector("#room-files").childNodes);
        loadFiles(true);
        if (pageMedia !== value.media_revision) return;
      } finally {
        switching = false;
      }
    }
    snapshot = value;
    lastRequestedAt = requestedAt;
    sampledAt = (requestedAt + performance.now()) / 2;
    applyState();
  }

  function signedIn(response) {
    if (!response.redirected) return true;
    status.textContent = "Сессия закончилась. Обновите страницу и войдите снова.";
    presence.hidden = true;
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
    if (stopped || polling || sending || selecting || switching) return;
    polling = true;
    const requestedAt = performance.now();
    try {
      const response = await roomRequest(room.dataset.stateUrl);
      if (!response) return;
      if (!response.ok) throw new Error("Room state unavailable");
      status.textContent = "";
      await acceptState(JSON.parse(response.body), requestedAt);
    } catch {
      status.textContent = "Связь с комнатой прервалась. Повторяем подключение…";
    } finally {
      polling = false;
    }
  }

  function showParticipants(names) {
    const key = JSON.stringify(names);
    if (key === renderedParticipants) return;
    renderedParticipants = key;
    const items = (names || []).map(name => {
      const item = document.createElement("li");
      item.textContent = name;
      return item;
    });
    participants.replaceChildren(...items);
    participants.hidden = !items.length;
    presenceStatus.textContent = names ? "В комнате пока никого" : "Не удалось обновить список";
    presenceStatus.hidden = Boolean(items.length);
  }

  function presenceData(action) {
    return new URLSearchParams({ action, visit, csrfmiddlewaretoken: csrfToken });
  }

  async function pollPresence(action = "heartbeat") {
    if (stopped || !visit || pollingVisit === visit) return;
    const currentVisit = visit;
    pollingVisit = currentVisit;
    try {
      const response = await roomRequest(presence.dataset.url, {
        method: "POST", body: presenceData(action),
      });
      if (!response || visit !== currentVisit) return;
      if (!response.ok) throw new Error("Room presence unavailable");
      showParticipants(JSON.parse(response.body).participants);
    } catch {
      if (visit === currentVisit) showParticipants(null);
    } finally {
      if (pollingVisit === currentVisit) pollingVisit = undefined;
    }
  }

  function enterRoom() {
    visit = Array.from(crypto.getRandomValues(new Uint32Array(4)), word => word.toString(16).padStart(8, "0")).join("");
    pollPresence("enter");
  }

  function leaveRoom() {
    if (!visit) return;
    const body = presenceData("leave");
    visit = undefined;
    const url = presence.dataset.url;
    if (navigator.sendBeacon?.(url, body)) return;
    fetch(url, { method: "POST", body, keepalive: true }).catch(() => {});
  }

  async function send(action, target) {
    if (!snapshot || stopped || sending || selecting || switching) return;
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
      await acceptState(JSON.parse(response.body), requestedAt);
      status.textContent = response.status === 409 ? "Другой участник уже изменил воспроизведение." : "";
    } catch {
      status.textContent = "Не удалось отправить команду.";
    } finally {
      sending = false;
      applyState();
    }
  }

  async function loadFiles(force = false) {
    if (stopped || (!force && !files.querySelector("[data-room-pending]"))) return;
    const media = pageMedia;
    try {
      const response = await roomRequest(files.dataset.url);
      if (!response) return;
      if (!response.ok) throw new Error("Torrent metadata unavailable");
      if (media !== pageMedia) return;
      files.innerHTML = response.body;
      applyState();
    } catch {
      if (media !== pageMedia) return;
      files.textContent = "Не удалось получить список файлов. Отправьте ссылку ещё раз.";
    }
    if (files.querySelector("[data-room-pending]")) setTimeout(loadFiles, 2000);
  }

  async function selectFile(form, submitter, automatic = false) {
    if (selecting || sending || switching || stopped || (automatic && !snapshot)) {
      video?.dispatchEvent(new Event("afime-next-failed"));
      return;
    }
    selecting = true;
    const before = pageMedia;
    const data = new FormData(form, submitter);
    if (automatic) data.set("automatic_revision", String(snapshot.revision));
    try {
      const response = await fetch(form.action, { method: "POST", body: data, signal: AbortSignal.timeout(12000) });
      if (!response.ok) throw new Error("Room file unavailable");
      const requestedAt = performance.now();
      const state = await roomRequest(room.dataset.stateUrl);
      if (!state?.ok) throw new Error("Room state unavailable");
      await acceptState(JSON.parse(state.body), requestedAt);
      if (pageMedia === before) video?.dispatchEvent(new Event("afime-next-failed"));
    } catch {
      player?.message("Не удалось открыть видео. Попробуйте ещё раз.");
      video?.dispatchEvent(new Event("afime-next-failed"));
    } finally {
      selecting = false;
    }
  }

  function bindVideo() {
    video = room.querySelector("video");
    if (!video) return;
    controls = room.querySelector("#video-controls");
    seek = room.querySelector("#video-seek");
    reconnect = room.querySelector("#room-reconnect");
    loadingPlayback = false;
    autoplayBlocked = false;
    alignedRevision = undefined;
    nextCorrectionAt = 0;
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
    video.addEventListener("afime-auto-next", event => send(event.detail ? "auto-on" : "auto-off", 0));
    video.addEventListener("afime-cancel-next", () => send("cancel-next", 0));
    video.addEventListener("afime-next", event => {
      const submitter = files.querySelector("[data-room-select] [name=next]");
      if (submitter) selectFile(submitter.form, submitter, event.detail);
    });
    reconnect.addEventListener("click", reconnectPlayback);
    video.addEventListener("emptied", () => { alignedRevision = undefined; });
    for (const event of ["loadedmetadata", "canplay", "durationchange"]) video.addEventListener(event, applyState);
  }

  files.addEventListener("submit", event => {
    if (!video || !event.target.hasAttribute("data-room-select")) return;
    event.preventDefault();
    selectFile(event.target, event.submitter);
  });
  bindVideo();
  presence.hidden = false;
  poll();
  enterRoom();
  loadFiles();
  setInterval(poll, 1000);
  setInterval(pollPresence, 10000);
  window.addEventListener("pagehide", leaveRoom);
  window.addEventListener("pageshow", event => { if (event.persisted) enterRoom(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    poll();
    pollPresence();
  });
})();
