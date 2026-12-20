(() => {
  "use strict";

  const video = document.querySelector(".player video");
  const form = document.querySelector("#playback-progress");
  const status = document.querySelector("#playback-status");
  const next = document.querySelector("#next-episode");
  const options = document.querySelector("#resume-options");
  let sequence = 0;
  let lastSaved = 0;
  let hasPlayed = false;
  let ended = false;
  let initialPosition = video.id === "mkv-video" ? 0 : Number(form.dataset.resumeAt);

  function seek(position) {
    video.currentTime = Number.isFinite(video.duration) ? Math.min(position, video.duration) : position;
  }

  function prepare() {
    if (initialPosition) {
      seek(initialPosition);
      initialPosition = 0;
    }
    options?.querySelectorAll("button").forEach(button => { button.disabled = false; });
  }

  function showFailure(failed) {
    status.textContent = failed ? "Позицию просмотра пока не удалось сохранить." : "";
    status.hidden = !failed;
  }

  function save(atEnd = false, leaving = false) {
    if (!hasPlayed || (ended && !atEnd) || video.dataset.reloading || video.seeking
        || video.readyState < 1 || !Number.isFinite(video.currentTime)) return;
    const duration = Number.isFinite(video.duration) ? Math.floor(video.duration) : 0;
    const position = Math.floor(video.currentTime);
    const payload = new URLSearchParams(new FormData(form));
    lastSaved = Date.now();
    payload.set("position", duration ? Math.min(position, duration) : position);
    payload.set("duration", duration);
    payload.set("sequence", ++sequence);
    payload.set("ended", atEnd ? "1" : "0");
    const sent = sequence;
    if (leaving && navigator.sendBeacon?.(form.action, payload)) return;
    fetch(form.action, {method: "POST", body: payload, keepalive: true})
      .then(response => { if (sent === sequence) showFailure(!response.ok); })
      .catch(() => { if (sent === sequence) showFailure(true); });
  }

  options?.addEventListener("click", event => {
    const choice = event.target.closest("button");
    if (!choice) return;
    seek(choice.name === "resume" ? Number(options.dataset.position) : 0);
    options.hidden = true;
    video.play().catch(() => {});
  });
  if (form.hasAttribute("data-auto-launch")) {
    const alternate = document.querySelector("#alternate-source");
    let switching = false;
    const retry = () => {
      if (!alternate || switching || hasPlayed || video.dataset.playbackState !== "error") return;
      switching = true;
      alternate.requestSubmit();
    };
    video.addEventListener("afime-playback-state", retry);
    retry();
    if (!switching) video.play().catch(() => {});
  }
  video.addEventListener("loadedmetadata", prepare);
  if (video.readyState >= 1) prepare();
  video.addEventListener("playing", () => {
    hasPlayed = true;
    ended = false;
    if (options) options.hidden = true;
  });
  video.addEventListener("timeupdate", () => {
    if (!video.paused && !video.seeking && Date.now() - lastSaved >= 12000) save();
  });
  video.addEventListener("pause", () => { if (!video.ended) save(); });
  video.addEventListener("seeked", () => save());
  video.addEventListener("ended", () => {
    ended = true;
    save(true);
    if (next) next.hidden = false;
  });
  video.addEventListener("afime-before-switch", () => save(false, true));
  window.addEventListener("pagehide", () => save(false, true), { capture: true, signal: window.afimePlayer.signal });
})();
