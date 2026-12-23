(() => {
  const player = window.afimePlayer;
  const { signal } = player;
  const theater = document.querySelector(".controlled-theater");
  const video = theater.querySelector("video");
  const button = theater.querySelector("[data-cast]");
  const form = theater.querySelector("[data-cast-source]");
  const status = theater.querySelector(".cast-status");
  const room = video.hasAttribute("data-room-player");
  if (!button || !window.PresentationRequest) return;
  button.hidden = false;
  button.onclick = () => errorMessage(window.isSecureContext
    ? "Google Cast загружается. Попробуйте ещё раз." : "Для Google Cast откройте сайт по HTTPS.");

  // Load Google's sender once, even when the player swaps episodes in place.
  if (!player.castReady) {
    player.castReady = new Promise(resolve => {
      window.__onGCastApiAvailable = available => {
        if (!available || !window.cast?.framework) return resolve(null);
        const context = cast.framework.CastContext.getInstance();
        context.setOptions({
          receiverApplicationId: chrome.cast.media.DEFAULT_MEDIA_RECEIVER_APP_ID,
          autoJoinPolicy: chrome.cast.AutoJoinPolicy.ORIGIN_SCOPED,
          resumeSavedSession: true,
        });
        resolve(context);
      };
      const script = document.createElement("script");
      script.src = "https://www.gstatic.com/cv/js/sender/v1/cast_sender.js?loadCastFramework=1";
      script.referrerPolicy = "no-referrer";
      script.onerror = () => resolve(null);
      document.head.append(script);
    });
  }

  let session, media, grant, timer;
  let lastPosition = 0;
  let revision, correctionAt = 0;
  let finished = false;
  let messageTimer;
  function errorMessage(text) {
    if (signal.aborted) return;
    player.message(text);
    clearTimeout(messageTimer);
    messageTimer = setTimeout(() => { if (!signal.aborted) player.message(""); }, 6000);
  }
  const update = () => video.dispatchEvent(new Event("afime-cast-update"));
  const failed = () => {
    errorMessage("Телевизор не выполнил команду.");
  };
  const remote = {
    get paused() { return finished || media.playerState === "PAUSED"; },
    get ended() { return finished; },
    get currentTime() { return lastPosition; },
    set currentTime(position) {
      if (finished) return;
      const seek = new chrome.cast.media.SeekRequest();
      seek.currentTime = lastPosition = position;
      media.seek(seek, tick, failed);
    },
    get volume() { return session.getVolume() ?? 1; },
    set volume(level) { session.setVolume(level).catch(failed); },
    get muted() { return session.isMute(); },
    set muted(value) { session.setMute(value).catch(failed); },
    play() {
      if (finished) return start(session);
      media.play(null, tick, failed);
      return Promise.resolve();
    },
    pause() { media.pause(null, tick, failed); },
    syncRoom(position, paused, version) {
      if (finished) {
        if (!paused && position < video.duration - 1) start(session, position);
        return;
      }
      if (media.playerState === "BUFFERING") return;
      const now = performance.now();
      if (revision === version && now < correctionAt) return;
      const threshold = revision === version ? 2 : .5;
      revision = version;
      correctionAt = now + 2500;
      if (Math.abs(position - lastPosition) > threshold) this.currentTime = position;
      if (paused !== this.paused) paused ? this.pause() : this.play();
    },
  };

  function revoke(link, failed) {
    if (!link) return;
    const body = new URLSearchParams({csrfmiddlewaretoken: form.elements.csrfmiddlewaretoken.value});
    if (failed) body.set("failed", link.path.match(/\/quality\/([^/]+)\//)?.[1] || "original");
    return fetch(link.stop, {method: "POST", body, keepalive: true}).catch(() => null);
  }

  function detach() {
    clearInterval(timer);
    media?.removeUpdateListener(onMedia);
    revoke(grant);
    grant = media = video.afimeCast = undefined;
    theater.removeAttribute("data-casting");
    status.hidden = true;
    button.removeAttribute("data-active");
    button.title = "Транслировать на телевизор";
    button.setAttribute("aria-label", button.title);
  }

  function stop(endSession) {
    const resume = video.afimeCast && !remote.paused;
    const position = lastPosition;
    player.castSession = null;
    detach();
    if (endSession) session.endSession(true);
    video.currentTime = position;
    if (resume && !room) video.play().catch(() => {});
    update();
  }

  function onMedia(alive) {
    if (!media || signal.aborted) return;
    if (media.idleReason === "FINISHED") {
      finished = true;
      lastPosition = video.duration;
      update();
    } else if (!alive || media.idleReason === "ERROR") {
      const error = media.idleReason === "ERROR";
      stop(false);
      if (error) errorMessage("Телевизор не смог воспроизвести этот поток.");
    }
  }

  function tick() {
    if (!media || signal.aborted) return;
    if (player.castContext.getCurrentSession() !== session) return stop(false);
    if (finished) return;
    const position = media.getEstimatedTime();
    if (Number.isFinite(position)) lastPosition = position;
    update();
  }

  function attach(link) {
    grant = link;
    player.castSession = session;
    video.afimeClosePip?.().catch(() => {});
    finished = false;
    revision = undefined;
    video.afimeCast = remote;
    video.pause();
    theater.setAttribute("data-casting", "");
    status.querySelector("span").textContent = "Трансляция · " + session.getCastDevice().friendlyName;
    const level = link.path?.match(/\/quality\/(low)?(\d+)\//);
    if (level) status.querySelector("span").textContent += " · H.264 " + level[2] + "p" +
      (level[1] ? " · сниженный битрейт" : "");
    status.hidden = false;
    button.setAttribute("data-active", "");
    button.title = "Остановить трансляцию";
    button.setAttribute("aria-label", button.title);
    player.message("");
    media.addUpdateListener(onMedia);
    timer = setInterval(tick, 1000);
    tick();
  }

  let restoring = false;
  async function restore() {
    const current = player.castContext.getCurrentSession();
    const active = current?.getMediaSession();
    const id = active?.media?.contentId;
    if (!id || media || restoring || button.disabled || signal.aborted || video.readyState < 1) return;
    if (!id.startsWith(location.origin + "/player/cast/") || active.playerState === "IDLE") return;
    const body = new FormData(form);
    body.set("path", new URL(id).pathname);
    restoring = true;
    try {
      const response = await fetch(form.dataset.resume, {method: "POST", body, signal});
      if (!response.ok || response.redirected) return;
      const link = await response.json();
      if (signal.aborted || media || button.disabled || player.castContext.getCurrentSession() !== current
          || current.getMediaSession()?.media?.contentId !== id) return;
      session = current;
      media = current.getMediaSession();
      lastPosition = media.getEstimatedTime();
      attach(link);
    } catch {
      // A stale or unrelated session must never interrupt local playback.
    } finally { restoring = false; }
  }

  // loadMedia can complete before the sender receives MEDIA_SESSION.
  async function loadReceiver(link, fmp4) {
    const sdk = chrome.cast.media;
    const url = new URL(link.path, location.origin).href;
    const info = new sdk.MediaInfo(url, link.type);
    info.metadata = new sdk.GenericMediaMetadata();
    info.metadata.title = document.querySelector(".watch-file")?.textContent.trim() || "afime";
    if (link.path.endsWith(".m3u8")) {
      const audioFormat = fmp4 ? sdk.HlsSegmentFormat?.FMP4 : sdk.HlsSegmentFormat?.TS;
      const videoFormat = fmp4 ? sdk.HlsVideoSegmentFormat?.FMP4 : sdk.HlsVideoSegmentFormat?.MPEG2_TS;
      if (audioFormat) info.hlsSegmentFormat = audioFormat;
      if (videoFormat) info.hlsVideoSegmentFormat = videoFormat;
    }
    const request = new sdk.LoadRequest(info);
    request.currentTime = lastPosition = video.currentTime;
    request.autoplay = !room || !video.paused || finished;
    const target = session;
    const event = cast.framework.SessionEventType?.MEDIA_SESSION;
    let received;
    const remember = e => {
      if (e.mediaSession?.media?.contentId === url) received = e.mediaSession;
    };
    if (event) target.addEventListener(event, remember);
    try {
      const code = await target.loadMedia(request);
      if (code) throw code;
      // Cold HLS starts can outlast the initial MEDIA_SESSION event.
      const height = Number(link.path.match(/\/quality\/(?:low)?(\d+)\//)?.[1]);
      const timeout = height >= 1080 ? 30000 : 15000;
      const started = performance.now();
      let notified = false;
      while (true) {
        if (signal.aborted || player.castContext.getCurrentSession() !== target) throw new Error("disconnected");
        const candidates = [target.getMediaSession(), received].filter(item => item?.media?.contentId === url);
        const active = candidates.find(item => item.playerState && item.playerState !== "IDLE");
        if (active) return active;
        if (candidates.some(item => item.idleReason === "ERROR")) throw new Error("load_failed");
        const elapsed = performance.now() - started;
        if (elapsed >= timeout) break;
        if (!notified && elapsed >= 3000) {
          player.message("Ждём подтверждения воспроизведения от телевизора…");
          notified = true;
        }
        await new Promise(resolve => setTimeout(resolve, 150));
      }
      throw new Error("no_media_session");
    } finally {
      if (event) target.removeEventListener(event, remember);
    }
  }

  const cancelled = error => error === "cancel" || error?.code === "cancel";

  let startNumber = 0;
  async function start(existing, restartAt = 0) {
    if (button.disabled || signal.aborted) return;
    const attempt = ++startNumber;
    button.disabled = true;
    let pending;
    let failure = "Не удалось подключиться к приёмнику Google Cast.";
    try {
      if (finished) {
        detach();
        video.currentTime = restartAt;
      }
      const context = player.castContext;
      if (!existing) await context.requestSession();
      session = existing || context.getCurrentSession();
      if (signal.aborted) return;
      if (!session) throw new Error();
      clearTimeout(messageTimer);
      player.message("Подключаем телевизор…");
      const body = new FormData(form);
      body.set("quality", video.dataset.quality || "");
      body.set("audio", document.getElementById("mkv-audio")?.value || "0");
      failure = "Не удалось получить ссылку на видео от afime.";
      const response = await fetch(form.action, {method: "POST", body, signal});
      if (response.redirected || response.status === 403 || response.status === 404) {
        failure = "Проверьте вход в afime и заново откройте видео.";
        throw new Error();
      }
      if (!response.ok) throw new Error("HTTP " + response.status);
      pending = await response.json();
      if (signal.aborted) return;
      failure = "Не удалось запустить видео на телевизоре.";
      const selected = body.get("quality");
      const originalMkv = body.has("mkv") && !selected;
      const root = pending.path.replace(/(?:quality\/(?:auto|[0-9]+)\/)?master\.m3u8$/, "");
      async function attemptLoad(quality, fmp4) {
        if (signal.aborted || context.getCurrentSession() !== session) throw new Error("disconnected");
        let result = "ready";
        try {
          media = await loadReceiver(pending, fmp4);
        } catch (error) {
          const code = typeof error === "string" ? error : error?.code || error?.message;
          result = code === "no_media_session" ? code :
            ["load_failed", "load_media_failed"].includes(code) ? "load_failed" : "other";
          throw error;
        } finally {
          if (pending.event && !signal.aborted) {
            const params = new URLSearchParams({quality, result,
              csrfmiddlewaretoken: form.elements.csrfmiddlewaretoken.value});
            const report = fetch(pending.event, {method:"POST", body:params,
              signal:AbortSignal.timeout(1500)}).catch(() => {});
            if (result !== "ready") await report;
          }
        }
      }
      try {
        await attemptLoad(selected || "original", originalMkv);
      } catch (error) {
        if (cancelled(error) || signal.aborted || context.getCurrentSession() !== session) throw error;
        const retries = [];
        if (originalMkv || selected === "auto") {
          failure = "afime не смог подготовить совместимый поток H.264.";
          const probe = await fetch(theater.querySelector("[data-quality-url]").dataset.qualityUrl, {signal});
          if (!probe.ok) throw new Error("HTTP " + probe.status);
          const {levels} = await probe.json();
          const highest = Math.max(...Object.keys(levels).map(Number));
          if (originalMkv && Number.isFinite(highest)) {
            retries.push(String(highest));
            if (highest > 720) retries.push("low" + highest);
          } else if (selected === "auto" && levels[720]) {
            retries.push("720");
          }
        } else if (Number(selected) > 720) {
          retries.push("low" + selected);
        }
        if (!retries.length) throw error;
        for (const quality of retries) {
          const height = quality.replace(/^low/, "");
          player.message("Подготавливаем H.264 · " + height + "p" +
            (quality.startsWith("low") ? " со сниженным битрейтом…" : "…"));
          pending.path = root + "quality/" + quality + "/master.m3u8";
          failure = "Не удалось запустить H.264 " + height + "p. Попробуйте режим «Авто».";
          try {
            await attemptLoad(quality, false);
            break;
          } catch (retryError) {
            if (quality === retries.at(-1) || cancelled(retryError) || signal.aborted ||
                context.getCurrentSession() !== session) throw retryError;
          }
        }
      }
      if (signal.aborted) return;
      attach(pending);
      pending = null;
    } catch (error) {
      if (signal.aborted) return;
      if (cancelled(error)) {
        player.message("");
      } else {
        player.castSession = null;
        const code = typeof error === "string" ? error : error?.code || error?.message;
        if (code === "no_media_session") {
          failure = "Телевизор не подтвердил запуск. Попробуйте режим «Авто».";
        }
        if (code === "disconnected") failure = "Соединение с телевизором прервано.";
        const safe = /^(?:[a-z_]{3,35}|HTTP \d{3})$/.test(code || "");
        const message = failure + (safe ? " (" + code + ")" : "");
        errorMessage(message);
        if (pending && ["load_failed", "load_media_failed", "no_media_session"].includes(code)) {
          const report = revoke(pending, true);
          pending = null;
          report.then(async response => {
            if (!response?.ok || response.status === 204) return;
            const {detail, stage, status} = await response.json();
            if (!detail || signal.aborted || video.afimeCast || button.disabled || attempt !== startNumber) return;
            const http = status ? " · " + stage + " HTTP " + status : "";
            errorMessage("Google Cast · " + detail + http + " (" + code + ")");
          }).catch(() => {});
        }
      }
    } finally {
      revoke(pending);
      button.disabled = false;
    }
  }

  player.castReady.then(context => {
    if (signal.aborted) return;
    if (!context) {
      button.onclick = () => errorMessage("Google Cast недоступен. Проверьте подключение и разрешения браузера.");
      return;
    }
    player.castContext = context;
    const unavailable = () => context.getCastState() === cast.framework.CastState.NO_DEVICES_AVAILABLE;
    let watchedSession;
    const mediaEvent = cast.framework.SessionEventType?.MEDIA_SESSION;
    function refresh() {
      const current = context.getCurrentSession();
      if (mediaEvent && current !== watchedSession) {
        watchedSession?.removeEventListener(mediaEvent, refresh);
        watchedSession = current;
        current?.addEventListener(mediaEvent, refresh);
      }
      if (video.afimeCast) return;
      button.title = unavailable() ? "Google Cast · телевизоры не найдены" : "Транслировать на телевизор";
      button.setAttribute("aria-label", button.title);
      if (!player.castSession) restore();
    }
    const events = cast.framework.CastContextEventType;
    const types = [events.CAST_STATE_CHANGED, events.SESSION_STATE_CHANGED];
    for (const type of types) context.addEventListener(type, refresh);
    refresh();
    button.onclick = () => {
      if (video.afimeCast) return stop(true);
      if (unavailable()) return errorMessage("Телевизор не найден. Проверьте, что устройства в одной сети и браузеру разрешён доступ к ней.");
      if (video.readyState < 1) return errorMessage("Дождитесь загрузки видео.");
      start();
    };
    status.querySelector("button").onclick = () => stop(true);
    video.addEventListener("loadedmetadata", refresh);
    window.addEventListener("pageshow", refresh, {signal});
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); }, {signal});
    video.addEventListener("play", () => { if (video.afimeCast) video.pause(); });
    signal.addEventListener("abort", () => {
      clearTimeout(messageTimer);
      for (const type of types) context.removeEventListener(type, refresh);
      watchedSession?.removeEventListener(mediaEvent, refresh);
      if (media) detach();
    }, {once: true});
    if (player.castSession && player.castSession === context.getCurrentSession()) {
      const resume = () => start(player.castSession);
      if (video.readyState >= 1) resume();
      else video.addEventListener("loadedmetadata", resume, {once: true, signal});
    }
  });
})();
