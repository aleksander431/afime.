(() => {
  const video = document.querySelector(".player-theater video");
  const status = document.querySelector("#video-error");
  const retry = document.querySelector("#video-retry");
  const previous = document.querySelector("#player-previous-source");
  if (!video || !status || !retry) return;
  const player = window.afimePlayer;
  const { signal } = player;
  const feedback = player.playbackFeedback(video, status, retry);

  const original = video.src;
  let hls;
  let timer;
  let recovery;
  let retried = false;
  let wantsPlay = !video.paused;
  let stablePosition;

  function clearWait() {
    clearTimeout(timer);
    timer = undefined;
  }

  function waitForVideo(text, failure) {
    if (signal.aborted || timer !== undefined || video.dataset.playbackState === "error") return;
    feedback(recovery ? "reconnecting" : "loading", text);
    timer = setTimeout(() => onFailure(true, failure), 32000);
  }

  function reloadVideo(position = recovery?.position ?? video.currentTime, resume = recovery?.resume ?? wantsPlay) {
    clearWait();
    recovery = { position, resume };
    stablePosition = undefined;
    retried = true;
    if (previous) previous.hidden = true;
    video.dataset.reloading = "true";
    feedback("reconnecting", video.dataset.transcode ? "Готовим видео в выбранном качестве…" : "Восстанавливаем видео с выбранной позиции…");
    hls?.destroy();
    hls = undefined;
    const url = video.dataset.transcode;
    if (url && window.Hls?.isSupported()) {
      const current = hls = new Hls({startPosition: position, maxMaxBufferLength: 30, backBufferLength: 60});
      current.on(Hls.Events.ERROR, (_, error) => {
        if (current === hls && error.fatal) onFailure(false, "Не удалось изменить качество. Выберите оригинал.");
      });
      current.loadSource(url);
      current.attachMedia(video);
    } else {
      video.src = url || original;
      video.load();
    }
    waitForVideo("Восстанавливаем видео с выбранной позиции…", "TorrServer не отдал видео с выбранной позиции.");
  }

  function onFailure(canRetry, reason) {
    clearWait();
    recovery ??= { position: video.currentTime, resume: wantsPlay };
    if (canRetry && !retried) {
      reloadVideo();
      return;
    }
    feedback("error", reason);
    if (previous) previous.hidden = false;
  }

  function onError() {
    const code = video.error?.code;
    if (!code) return;
    const failure = code === MediaError.MEDIA_ERR_DECODE
      ? "Браузер не смог декодировать видео. Попробуйте другой файл."
      : "Браузер не смог получить или открыть видео от TorrServer.";
    onFailure(code === MediaError.MEDIA_ERR_NETWORK || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED, failure);
  }

  function onReady() {
    if (video.seeking || video.error || video.readyState < 3) return;
    clearWait();
    const saved = recovery;
    recovery = undefined;
    delete video.dataset.reloading;
    feedback("ready");
    if (saved?.resume && !video.hasAttribute("data-room-player")) video.play().catch(() => {});
  }

  video.addEventListener("loadedmetadata", () => {
    if (recovery?.position) {
      video.currentTime = Math.min(recovery.position, Number.isFinite(video.duration) ? video.duration : Infinity);
    } else if (!recovery && video.paused) {
      clearWait();
      feedback("ready");
    }
  });
  video.addEventListener("afime-quality", () => reloadVideo());
  signal.addEventListener("abort", () => hls?.destroy(), {once: true});
  video.addEventListener("play", () => { wantsPlay = true; });
  video.addEventListener("pause", () => {
    if (!recovery && !video.error) {
      wantsPlay = false;
      if (!video.seeking) {
        clearWait();
        if (video.dataset.playbackState !== "error") feedback("ready");
      }
    }
  });
  video.addEventListener("error", onError);
  for (const event of ["canplay", "playing", "seeked"]) video.addEventListener(event, onReady);
  for (const event of ["waiting", "stalled", "seeking"]) video.addEventListener(event, cause => {
    stablePosition = undefined;
    if (cause.type === "seeking") clearWait();
    if (!video.paused || video.seeking) {
      if (video.seeking) waitForVideo("Ждём данные для выбранной позиции…", "TorrServer не отдал данные после перемотки.");
      else waitForVideo("Ждём данные видео от TorrServer…", "TorrServer не отдал следующую часть видео.");
    }
  });
  video.addEventListener("timeupdate", () => {
    if (!retried || recovery || video.paused || video.seeking || video.readyState < 3) return;
    stablePosition ??= video.currentTime;
    if (video.currentTime - stablePosition >= 3) retried = false;
  });
  retry.addEventListener("click", () => reloadVideo());
  video.addEventListener("afime-retry", event => reloadVideo(event.detail.position, event.detail.resume));
  window.addEventListener("pagehide", clearWait, { signal });
  signal.addEventListener("abort", clearWait, { once: true });
  if (video.error) onError();
  else if (video.readyState < 1) {
    waitForVideo("Ждём первые данные видео от TorrServer…", "TorrServer не отдал первые данные видео.");
  }
})();
