(() => {
  const video = document.querySelector(".player-theater video");
  const status = document.querySelector("#video-error");
  const retry = document.querySelector("#video-retry");
  const previous = document.querySelector("#player-previous-source");
  if (!video || !status || !retry) return;
  const { signal } = window.afimePlayer;

  let timer;
  let recovery;
  let retried = false;
  let wantsPlay = !video.paused;
  let stablePosition;

  function clearWait() {
    clearTimeout(timer);
    timer = undefined;
  }

  function showStatus(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  function waitForVideo(text) {
    if (signal.aborted || timer !== undefined) return;
    showStatus(text);
    timer = setTimeout(() => onFailure(true), 32000);
  }

  function reloadVideo() {
    clearWait();
    recovery ??= { position: video.currentTime, resume: wantsPlay };
    stablePosition = undefined;
    retried = true;
    retry.hidden = true;
    if (previous) previous.hidden = true;
    video.dataset.reloading = "true";
    video.load();
    waitForVideo("Восстанавливаем видео с выбранной позиции…");
  }

  function onFailure(canRetry) {
    clearWait();
    if (canRetry && !retried) {
      reloadVideo();
      return;
    }
    showStatus("Видео не загрузилось. Повторите загрузку или выберите другой файл.");
    retry.hidden = false;
    if (previous) previous.hidden = false;
  }

  function onError() {
    const code = video.error?.code;
    if (code) onFailure(code === MediaError.MEDIA_ERR_NETWORK || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED);
  }

  function onReady() {
    if (video.seeking || video.error || video.readyState < 3) return;
    clearWait();
    const saved = recovery;
    recovery = undefined;
    delete video.dataset.reloading;
    retry.hidden = true;
    showStatus("");
    if (saved?.resume && !video.hasAttribute("data-room-player")) video.play().catch(() => {});
  }

  video.addEventListener("loadedmetadata", () => {
    if (!recovery?.position) return;
    video.currentTime = Math.min(recovery.position, Number.isFinite(video.duration) ? video.duration : Infinity);
  });
  video.addEventListener("play", () => { wantsPlay = true; });
  video.addEventListener("pause", () => {
    if (!recovery && !video.error) {
      wantsPlay = false;
      if (!video.seeking) {
        clearWait();
        if (retry.hidden) showStatus("");
      }
    }
  });
  video.addEventListener("error", onError);
  for (const event of ["canplay", "playing", "seeked"]) video.addEventListener(event, onReady);
  for (const event of ["waiting", "stalled", "seeking"]) video.addEventListener(event, cause => {
    stablePosition = undefined;
    if (cause.type === "seeking") clearWait();
    if (!video.paused || video.seeking) {
      waitForVideo(video.seeking ? "Ждём данные для выбранной позиции…" : "Ждём данные от TorrServer…");
    }
  });
  video.addEventListener("timeupdate", () => {
    if (!retried || recovery || video.paused || video.seeking || video.readyState < 3) return;
    stablePosition ??= video.currentTime;
    if (video.currentTime - stablePosition >= 3) retried = false;
  });
  retry.addEventListener("click", reloadVideo);
  window.addEventListener("pagehide", clearWait, { signal });
  signal.addEventListener("abort", clearWait, { once: true });
  onError();
})();
