(() => {
  const theater = document.querySelector(".controlled-theater");
  if (!theater) return;
  const video = theater.querySelector("video");
  const controls = theater.querySelector("#video-controls");
  const toggle = controls.querySelector("#video-toggle");
  const sound = controls.querySelector("#video-sound");
  const fullscreen = controls.querySelector("#video-fullscreen");
  const volume = controls.querySelector("#video-volume");
  const seek = controls.querySelector("#video-seek");
  const clock = controls.querySelector("#video-time");
  const inRoom = video.hasAttribute("data-room-player");
  let lastVolume = 1;
  let controlsTimer;
  let dragging = false;

  function timeLabel(value) {
    const seconds = Math.max(0, Math.floor(value));
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds / 60) % 60;
    const base = `${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
    return hours ? `${hours}:${base}` : base;
  }

  function setButtonState(button, alternate, label) {
    button.toggleAttribute("data-active", alternate);
    button.setAttribute("aria-label", label);
    button.title = label;
  }

  function updateClock(position) {
    const time = timeLabel(position);
    const total = Number.isFinite(video.duration) && video.duration > 0 ? timeLabel(video.duration) : "";
    clock.textContent = total ? `${time} / ${total}` : time;
    seek.setAttribute("aria-valuetext", total ? `${time} из ${total}` : time);
  }

  function updatePlayback({ paused, position, busy = false }) {
    const duration = video.duration;
    const hasDuration = Number.isFinite(duration) && duration > 0;
    const label = paused ? "Воспроизвести" : "Пауза";
    setButtonState(toggle, !paused, inRoom ? `${label} для всех` : label);
    toggle.disabled = busy || video.readyState < 1;
    seek.disabled = busy || !hasDuration;
    if (hasDuration) seek.max = String(duration);
    if (!dragging && !busy) seek.value = String(position);
    updateClock(dragging ? Number(seek.value) : position);
  }

  function updateVolume() {
    if (video.volume > 0) lastVolume = video.volume;
    const muted = video.muted || video.volume === 0;
    volume.value = muted ? "0" : String(Math.round(video.volume * 100));
    setButtonState(sound, muted, muted ? "Включить звук" : "Выключить звук");
  }

  function showControls() {
    theater.removeAttribute("data-controls-hidden");
    clearTimeout(controlsTimer);
    if (!video.paused) {
      controlsTimer = setTimeout(() => theater.setAttribute("data-controls-hidden", ""), 3000);
    }
  }

  toggle.addEventListener("click", () => {
    if (inRoom) video.dispatchEvent(new Event("afime-toggle"));
    else if (video.paused) video.play().catch(() => {});
    else video.pause();
  });
  seek.addEventListener("pointerdown", () => { dragging = true; });
  seek.addEventListener("pointerup", () => { dragging = false; });
  seek.addEventListener("pointercancel", () => { dragging = false; });
  seek.addEventListener("input", () => updateClock(Number(seek.value)));
  seek.addEventListener("change", () => {
    dragging = false;
    const position = Number(seek.value);
    if (inRoom) video.dispatchEvent(new CustomEvent("afime-seek-to", { detail: position }));
    else video.currentTime = position;
  });

  sound.addEventListener("click", () => {
    if (video.muted || video.volume === 0) {
      if (video.volume === 0) video.volume = lastVolume;
      video.muted = false;
      if (inRoom) video.dispatchEvent(new Event("afime-reconnect"));
    } else {
      video.muted = true;
    }
    updateVolume();
  });
  volume.addEventListener("input", () => {
    const level = Number(volume.value) / 100;
    video.volume = level;
    video.muted = level === 0;
    updateVolume();
    if (inRoom && level > 0) video.dispatchEvent(new Event("afime-reconnect"));
  });
  video.addEventListener("volumechange", updateVolume);
  updateVolume();

  const canExpand = document.fullscreenEnabled && theater.requestFullscreen;
  fullscreen.hidden = !(canExpand || video.webkitEnterFullscreen);
  fullscreen.addEventListener("click", () => {
    if (document.fullscreenElement === theater) document.exitFullscreen().catch(() => {});
    else if (canExpand) theater.requestFullscreen().catch(() => {});
    else video.webkitEnterFullscreen?.();
  });
  document.addEventListener("fullscreenchange", () => {
    const expanded = document.fullscreenElement === theater;
    setButtonState(fullscreen, expanded, expanded ? "Выйти из полноэкранного режима" : "На весь экран");
    showControls();
  });
  for (const event of ["pointermove", "pointerdown", "focusin"]) theater.addEventListener(event, showControls);
  for (const event of ["play", "pause", "ended"]) video.addEventListener(event, showControls);
  if (inRoom) {
    video.addEventListener("afime-controls-state", event => updatePlayback(event.detail));
  } else {
    function updateLocalPlayback() {
      updatePlayback({ paused: video.paused, position: video.currentTime });
    }
    for (const event of ["loadedmetadata", "emptied", "durationchange", "timeupdate", "play", "pause", "ended"]) {
      video.addEventListener(event, updateLocalPlayback);
    }
    updateLocalPlayback();
  }
  video.controls = false;
  controls.hidden = false;
})();
