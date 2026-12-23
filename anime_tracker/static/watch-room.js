(() => {
  const room = document.querySelector("#watch-room");
  if (!room) return;
  const guest = room.hasAttribute("data-guest");
  const status = document.querySelector("#room-status");
  const files = document.querySelector("#room-files");
  const presence = document.querySelector("#room-presence");
  const participants = presence?.querySelector("ul");
  const presenceStatus = presence?.querySelector("span");
  const csrfToken = guest ? null : room.querySelector(".room-source [name=csrfmiddlewaretoken]").value;
  const player = window.afimePlayer;
  let video;
  let controls;
  let seek;
  let reconnect;
  let catchUpButton;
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
  let presenceTimer;
  let reportedActivity;
  let renderedParticipants;
  let stopped = false;
  let connectionLost = false;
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
    schedulePresence();
  }

  function catchUp() {
    if (!snapshot || switching || stopped) return;
    alignedRevision = undefined;
    if (video.dataset.playbackState === "error") {
      video.dispatchEvent(new CustomEvent("afime-retry", {
        detail: { position: position(), resume: !snapshot.paused },
      }));
    }
    reconnectPlayback();
    poll();
  }

  function applyState() {
    if (!video || !snapshot) return;
    catchUpButton.disabled = false;
    const target = position();
    const duration = video.duration;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const atEnd = hasDuration && target >= duration;
    const paused = snapshot.paused || atEnd;
    video.dispatchEvent(new CustomEvent("afime-controls-state", {
      detail: {
        paused, position: target, busy: sending,
        atEnd, hasNext: Boolean(files?.querySelector("[name=next]")),
        autoNext: snapshot.auto_next, autoAllowed: !snapshot.paused,
        nextCancelled: snapshot.next_cancelled,
      },
    }));
    if (video.afimeCast) {
      video.afimeCast.syncRoom(target, paused, snapshot.revision);
      return;
    }
    if (video.readyState < 1 || video.dataset.reloading || video.dataset.playbackState === "error") return;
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
          schedulePresence();
        }
      }).finally(() => { loadingPlayback = false; });
    }
  }

  async function acceptState(value, requestedAt) {
    if (switching) return;
    if (snapshot && (value.revision < snapshot.revision
      || (value.revision === snapshot.revision && requestedAt < lastRequestedAt))) return;
    if (value.media_revision !== pageMedia) {
      if (guest || !video || !value.media_revision) {
        stopped = true;
        location.reload();
        return;
      }
      switching = true;
      schedulePresence();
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
        const current = room.querySelector("[data-current-file]");
        current.replaceWith(page.querySelector("[data-current-file]"));
        snapshot = undefined;
        bindVideo();
        files.replaceChildren(...page.querySelector("#room-files").childNodes);
        loadFiles(true);
        if (pageMedia !== value.media_revision) return;
      } finally {
        switching = false;
        schedulePresence();
      }
    }
    snapshot = value;
    lastRequestedAt = requestedAt;
    sampledAt = (requestedAt + performance.now()) / 2;
    applyState();
    schedulePresence();
  }

  function signedIn(response) {
    if (!response.redirected) return true;
    status.textContent = "Сессия закончилась. Обновите страницу и войдите снова.";
    if (presence) presence.hidden = true;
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
      if (guest && response.status === 410) {
        stopped = true;
        video?.pause();
        location.reload();
        return;
      }
      if (!response.ok) throw new Error("Room state unavailable");
      if (connectionLost) {
        connectionLost = false;
        schedulePresence();
      }
      status.textContent = "";
      await acceptState(JSON.parse(response.body), requestedAt);
    } catch {
      if (!connectionLost) {
        connectionLost = true;
        schedulePresence();
      }
      status.textContent = "Связь с комнатой прервалась. Повторяем подключение…";
    } finally {
      polling = false;
    }
  }

  function showParticipants(names, activity = {}) {
    const key = JSON.stringify([names, activity]);
    if (key === renderedParticipants) return;
    renderedParticipants = key;
    const items = (names || []).map(name => {
      const item = document.createElement("li");
      item.textContent = name;
      if (Object.hasOwn(activity, name)) {
        const label = document.createElement("small");
        label.textContent = activity[name];
        item.append(label);
      }
      return item;
    });
    participants.replaceChildren(...items);
    participants.hidden = !items.length;
    presenceStatus.textContent = names ? "В комнате пока никого" : "Не удалось обновить список";
    presenceStatus.hidden = Boolean(items.length);
  }

  function roomActivity() {
    if (connectionLost || switching || autoplayBlocked) return "reconnecting";
    if (!video) return "present";
    const state = video.dataset.playbackState;
    if (state === "reconnecting" || state === "error") return state;
    if (!snapshot || state === "loading" || video.seeking || video.readyState < 2) return "loading";
    return (video.afimeCast || video).paused ? "paused" : "watching";
  }

  function schedulePresence() {
    if (!visit || stopped || reportedActivity === roomActivity() || presenceTimer !== undefined) return;
    presenceTimer = setTimeout(() => {
      presenceTimer = undefined;
      if (reportedActivity !== roomActivity()) pollPresence();
    }, 500);
  }

  function presenceData(action, activity = "") {
    return new URLSearchParams({ action, visit, status: activity, csrfmiddlewaretoken: csrfToken });
  }

  async function pollPresence(action = "heartbeat") {
    if (stopped || !visit || pollingVisit === visit) return;
    const currentVisit = visit;
    pollingVisit = currentVisit;
    const activity = roomActivity();
    try {
      const response = await roomRequest(presence.dataset.url, {
        method: "POST", body: presenceData(action, activity),
      });
      if (!response || visit !== currentVisit) return;
      if (!response.ok) throw new Error("Room presence unavailable");
      const data = JSON.parse(response.body);
      reportedActivity = activity;
      showParticipants(data.participants, data.activity);
    } catch {
      if (visit === currentVisit) showParticipants(null);
    } finally {
      if (pollingVisit === currentVisit) pollingVisit = undefined;
    }
    if (reportedActivity === activity) schedulePresence();
  }

  function enterRoom() {
    reportedActivity = undefined;
    visit = Array.from(crypto.getRandomValues(new Uint32Array(4)), word => word.toString(16).padStart(8, "0")).join("");
    pollPresence("enter");
  }

  function leaveRoom() {
    if (!visit) return;
    const body = presenceData("leave");
    visit = undefined;
    clearTimeout(presenceTimer);
    presenceTimer = undefined;
    const url = presence.dataset.url;
    if (navigator.sendBeacon?.(url, body)) return;
    fetch(url, { method: "POST", body, keepalive: true }).catch(() => {});
  }

  async function send(action, target) {
    if (guest) return;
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
      const active = files.querySelector("[aria-current]");
      if (active) {
        const list = active.parentElement;
        list.scrollTop = active.offsetTop - (list.clientHeight - active.offsetHeight) / 2;
      }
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
    if (guest) {
      controls.querySelector("#video-toggle").hidden = true;
      controls.querySelector("[data-autonext]").closest("label").hidden = true;
      if (!controls.querySelector("#mkv-audio")) controls.querySelector("details").hidden = true;
      seek.style.pointerEvents = "none";
      seek.tabIndex = -1;
    }
    reconnect = room.querySelector("#room-reconnect");
    catchUpButton = room.querySelector("#room-catch-up");
    loadingPlayback = false;
    autoplayBlocked = false;
    alignedRevision = undefined;
    nextCorrectionAt = 0;
    if ("mediaSession" in navigator) {
      // Keep native PiP controls on the same command path as the room toolbar.
      const actions = {
        play: () => send("play", position() >= video.duration ? 0 : position()),
        pause: () => send("pause", position()),
        seekto: ({ seekTime }) => send("seek", seekTime),
        seekbackward: ({ seekOffset }) => send("seek", Math.max(0, position() - (seekOffset || 10))),
        seekforward: ({ seekOffset }) => send("seek", Math.min(video.duration, position() + (seekOffset || 10))),
      };
      function bindActions(active) {
        for (const [name, action] of Object.entries(actions)) {
          try {
            navigator.mediaSession.setActionHandler(name, active ? details => {
              if (!guest && snapshot && !video.afimeCast) action(details);
            } : null);
          } catch { /* Some browsers only implement play and pause. */ }
        }
      }
      video.addEventListener("enterpictureinpicture", () => bindActions(true), { signal: player.signal });
      video.addEventListener("leavepictureinpicture", () => bindActions(false), { signal: player.signal });
      player.signal.addEventListener("abort", () => bindActions(false), { once: true });
    }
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
    catchUpButton.addEventListener("click", catchUp);
    video.addEventListener("emptied", () => { alignedRevision = undefined; });
    for (const event of ["loadedmetadata", "canplay", "durationchange"]) video.addEventListener(event, applyState);
    for (const event of ["afime-playback-state", "play", "pause", "ended", "canplay", "seeking", "seeked"]) {
      video.addEventListener(event, schedulePresence);
    }
  }

  files?.addEventListener("submit", event => {
    if (!video || !event.target.hasAttribute("data-room-select")) return;
    event.preventDefault();
    selectFile(event.target, event.submitter);
  });
  bindVideo();
  // Keep commands on the existing CSRF-protected endpoints. The socket only receives state.
  let socket;
  let lastPush = 0;
  let retryAt = 0;
  let retryDelay = 2000;
  let suspended = false;
  function connect() {
    if (socket || stopped || suspended || !window.WebSocket || Date.now() < retryAt) return;
    const url = new URL("live/", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    retryAt = Date.now() + retryDelay;
    try { socket = new WebSocket(url); } catch { return; }
    const current = socket;
    current.onmessage = async event => {
      if (stopped || current !== socket) return;
      try {
        const state = JSON.parse(event.data);
        lastPush = Date.now();
        retryDelay = 2000;
        if (connectionLost) {
          connectionLost = false;
          status.textContent = "";
          schedulePresence();
        }
        await acceptState(state, performance.now());
      } catch { current.close(); }
    };
    current.onclose = () => {
      if (current !== socket) return;
      socket = null;
      lastPush = 0;
      retryAt = Date.now() + retryDelay;
      retryDelay = Math.min(retryDelay * 2, 60000);
      if (!suspended) poll();
    };
  }
  function refreshRoom() {
    if (stopped || suspended) return;
    if (lastPush && Date.now() - lastPush < 35000) {
      applyState();
      return;
    }
    if (lastPush) socket?.close();
    connect();
    poll();
  }
  window.addEventListener("pagehide", () => {
    suspended = true;
    socket?.close();
    socket = null;
    lastPush = 0;
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) {
      suspended = false;
      retryAt = 0;
      refreshRoom();
    }
  });
  refreshRoom();
  setInterval(refreshRoom, 1000);
  if (guest) {
    const expiry = room.querySelector("time");
    const until = Date.parse(expiry.dateTime);
    expiry.textContent = new Date(until).toLocaleString("ru");
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
    window.addEventListener("pageshow", poll);
    setTimeout(() => {
      stopped = true;
      video?.pause();
      location.reload();
    }, Number(room.dataset.guest) || 1000);
    return;
  }
  presence.hidden = false;
  enterRoom();
  loadFiles();
  setInterval(pollPresence, 10000);
  window.addEventListener("pagehide", leaveRoom);
  window.addEventListener("pageshow", event => { if (event.persisted) enterRoom(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    poll();
    pollPresence();
  });
})();

document.getElementById("room-search")?.addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  if (button.disabled) return;
  const results = document.getElementById("room-results");
  button.disabled = true;
  results.textContent = "Ищем на RuTracker… Это может занять до 45 секунд.";
  try {
    const response = await fetch(form.action, {
      method: "POST", body: new FormData(form), redirect: "error", signal: AbortSignal.timeout(50000)
    });
    if (!response.ok) throw new Error();
    results.innerHTML = await response.text();
  } catch {
    results.textContent = "Поиск не удался. Повторите попытку.";
  } finally {
    button.disabled = false;
  }
});
