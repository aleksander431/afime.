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
  const menuVolume = controls.querySelector("[data-menu-volume]");
  menuVolume.oninput = () => {
    volume.value = menuVolume.value;
    volume.dispatchEvent(new Event("input"));
  };
  function updateBuffer() {
    const ranges = video.buffered;
    const duration = video.duration;
    const stops = [];
    if (!video.afimeCast && Number.isFinite(duration) && duration > 0) {
      for (let i = 0; i < ranges.length; i++) {
        const start = Math.min(100, ranges.start(i) * 100 / duration);
        const end = Math.min(100, ranges.end(i) * 100 / duration);
        stops.push("transparent " + start + "%", "#ffffff80 " + start + "% " + end + "%", "transparent " + end + "%");
      }
    }
    seek.style.setProperty("--buffer", stops.length ? "linear-gradient(to right," + stops.join(",") + ")" : "none");
  }
  for (const event of ["progress", "durationchange", "emptied", "seeked", "afime-cast-update"]) {
    video.addEventListener(event, updateBuffer);
  }
  updateBuffer();
  const clock = controls.querySelector("#video-time");
  const badge = controls.querySelector(".stream-badge");
  const stats = controls.querySelector("[data-stream-stats]");
  const jump = document.createElement("span");
  jump.className = "seek-feedback";
  theater.append(jump);
  function streamInfo() {
    const h = video.videoHeight;
    badge.hidden = !h || !!video.afimeCast;
    badge.textContent = (video.dataset.quality === "auto" ? "AUTO · " : "") + (h === 2160 ? "4K" : h + "p");
    if (!controls.querySelector("details").open) return;
    let ahead = 0;
    for (let i=0; i<video.buffered.length; i++) {
      if (video.buffered.start(i) <= video.currentTime && video.buffered.end(i) >= video.currentTime)
        ahead = video.buffered.end(i) - video.currentTime;
    }
    stats.textContent = h ? video.videoWidth + " × " + h + " · Буфер " + Math.floor(ahead) + " с" : "Подготовка видео…";
  }
  controls.querySelector("details").addEventListener("toggle", streamInfo);
  for (const event of ["loadedmetadata","resize","progress","emptied","afime-cast-update","afime-quality"]) {
    video.addEventListener(event, streamInfo);
  }
  streamInfo();
  const inRoom = video.hasAttribute("data-room-player");
  const player = window.afimePlayer;
  const output = () => video.afimeCast || video;
  const { signal } = player;
  const autoNext = controls.querySelector("[data-autonext]");
  const overlay = theater.querySelector("[data-player-next-overlay]");
  const countdown = overlay.querySelector("[data-countdown]");
  const cancelNext = overlay.querySelector("[data-cancel-next]");
  const personalNext = inRoom ? null : document.querySelector("[data-player-next]");
  const layoutRoot = theater.closest(".watch-layout");
  const switcher = layoutRoot?.querySelector(".watch-switch");
  const episodes = layoutRoot?.querySelector(".watch-episodes");
  const releases = layoutRoot?.querySelector("#watch-releases, .more-releases");
  if (switcher && episodes && releases) {
    switcher.hidden = false;
    const [seriesButton, sourcesButton] = switcher.querySelectorAll("button");
    function showSources(active) {
      seriesButton.setAttribute("aria-pressed", String(!active));
      sourcesButton.setAttribute("aria-pressed", String(active));
      episodes.hidden = active;
      releases.hidden = !active;
    }
    seriesButton.onclick = () => showSources(false);
    sourcesButton.onclick = () => showSources(true);
    layoutRoot.querySelector('a[href="#watch-releases"]')?.addEventListener("click", () => showSources(true));
    showSources(location.hash === "#watch-releases" || (releases.id && matchMedia("(min-width:48.01rem)").matches));
  }
  const menu = controls.querySelector("details");
  window.afimeSheet(menu.querySelector(".video-settings"), "Настройки плеера", "(max-width: 42rem)", signal);
  const filename = theater.parentElement.querySelector(".watch-file")?.textContent;
  const magnet = document.querySelector(".magnet-title");
  if (filename && magnet) {
    const match = filename.match(/^(.+?)[ ._-]+(s\d{1,3}e\d{1,4})/i);
    magnet.textContent = match ? match[1].replace(/[._]+/g, " ") + " · " + match[2].toUpperCase() : "Плеер";
  }
  function playbackLayout() {
    document.body.classList.toggle("watching", !video.paused || !!video.afimeCast);
  }
  for (const event of ["play", "pause", "afime-cast-update"]) video.addEventListener(event, playbackLayout, {signal});
  playbackLayout();
  signal.addEventListener("abort", () => document.body.classList.remove("watching"), {once:true});
  document.addEventListener("click", event => {
    if (!menu.contains(event.target)) menu.open = false;
  }, { signal });
  menu.addEventListener("keydown", event => {
    if (event.key === "Escape" && menu.open) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  });
  function setting(name, apply) {
    const select = controls.querySelector("[data-" + name + "]");
    if (!select) return;
    const saved = player.preference(name);
    if ([...select.options].some(option => option.value === saved)) select.value = saved;
    apply(select.value);
    select.addEventListener("change", () => {
      player.preference(name, select.value);
      apply(select.value);
    });
  }
  setting("cue-size", value => video.style.setProperty("--cue-size", value + "%"));
  setting("cue-color", value => video.style.setProperty("--cue-color", value));
  const pip = controls.querySelector("[data-pip]");
  pip.hidden = !(document.pictureInPictureEnabled && video.requestPictureInPicture);
  function menuLabel(target, icon, text) {
    const svg = icon.querySelector("svg").cloneNode(true);
    svg.removeAttribute("id");
    target.replaceChildren(svg, text);
  }
  const menuPip = controls.querySelector("[data-menu-pip]");
  menuLabel(menuPip, pip, menuPip.textContent);
  menuPip.hidden = pip.hidden;
  let pipTransition;
  let leavingPlayer = false;
  function canOpenPip() {
    return !leavingPlayer && !signal.aborted && video.isConnected && !video.afimeCast &&
      !video.error && !video.seeking && !video.dataset.reloading && !video.ended &&
      video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0;
  }
  function updatePip() {
    const active = document.pictureInPictureElement === video;
    pip.disabled = menuPip.disabled = !!pipTransition || (!active && !canOpenPip());
  }
  for (const event of ["loadeddata", "canplay", "playing", "emptied", "error", "ended",
                       "seeking", "seeked", "resize", "afime-cast-update", "afime-playback-state"]) {
    video.addEventListener(event, updatePip, {signal});
  }
  updatePip();
  for (const event of ["enterpictureinpicture", "leavepictureinpicture"]) {
    video.addEventListener(event, () => {
      const active = event === "enterpictureinpicture";
      menuLabel(menuPip, pip, active ? "Вернуть видео в плеер" : "Картинка в картинке");
      setButtonState(pip, active, active ? "Вернуть видео в плеер" : "Картинка в картинке");
      updatePip();
    }, {signal});
  }
  async function togglePip() {
    if (pipTransition || leavingPlayer || signal.aborted) return;
    const exiting = document.pictureInPictureElement === video;
    if (!exiting && !canOpenPip()) return;
    menu.open = false;
    try {
      pipTransition = exiting ? document.exitPictureInPicture() : video.requestPictureInPicture();
      updatePip();
      await pipTransition;
    } catch {
      if (!signal.aborted && !leavingPlayer) player.message("Не удалось переключить режим «Картинка в картинке».");
    } finally {
      pipTransition = undefined;
      updatePip();
    }
  }
  pip.onclick = menuPip.onclick = togglePip;
  video.afimeClosePip = async (switching = false) => {
    leavingPlayer = switching;
    updatePip();
    try {
      await pipTransition?.catch(() => {});
      if (document.pictureInPictureElement === video) await document.exitPictureInPicture();
    } finally {
      leavingPlayer = false;
      updatePip();
    }
  };
  if (!inRoom) {
    setting("speed", value => { video.defaultPlaybackRate = video.playbackRate = Number(value); });
    controls.querySelector("[data-skip]").onclick = () => {
      if (Number.isFinite(video.duration)) output().currentTime = Math.min(video.duration, output().currentTime + 90);
      menu.open = false;
    };
    const cinema = controls.querySelector("[data-cinema]");
    const layout = theater.closest(".watch-layout");
    const menuCinema = controls.querySelector("[data-menu-cinema]");
    controls.querySelector("[data-menu-skip]").onclick = () => controls.querySelector("[data-skip]").click();
    const skip = controls.querySelector("[data-menu-skip]");
    menuLabel(skip, controls.querySelector("[data-skip]"), skip.textContent);
    menuCinema.onclick = () => cinema.click();
    function updateCinema() {
      const active = layout.classList.contains("cinema");
      setButtonState(cinema, active, active ? "Выйти из режима кинотеатра" : "Режим кинотеатра");
      menuLabel(menuCinema, cinema, cinema.title);
    }
    const savedCinema = player.preference("cinema");
    if (typeof savedCinema === "boolean") layout.classList.toggle("cinema", savedCinema);
    updateCinema();
    cinema.onclick = () => {
      player.preference("cinema", layout.classList.toggle("cinema"));
      updateCinema();
      menu.open = false;
      theater.scrollIntoView({block: "center"});
    };
    const sleep = controls.querySelector("[data-sleep]");
    let timer;
    function schedule() {
      clearTimeout(timer);
      const left = player.sleepUntil - Date.now();
      if (left > 0) {
        sleep.value = player.sleepMinutes;
        timer = setTimeout(() => {
          cancelled = true;
          stopCountdown();
          output().pause();
          sleep.value = "0";
          player.sleepUntil = 0;
          player.message("Таймер сна остановил воспроизведение.");
          setTimeout(() => { if (!signal.aborted) player.message(""); }, 3500);
        }, left);
      }
    }
    sleep.onchange = () => {
      player.sleepMinutes = sleep.value;
      player.sleepUntil = Date.now() + Number(sleep.value) * 60000;
      schedule();
    };
    signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
    schedule();
  }
  let lastVolume = 1;
  let controlsTimer;
  let playbackClickTimer;
  let dragging = false;
  let countdownTimer;
  let atEnd = false;
  let hasNext = Boolean(personalNext);
  let autoAllowed = true;
  let cancelled = false;
  let nextFailed = false;
  let advancing = false;

  function stopCountdown() {
    clearInterval(countdownTimer);
    countdownTimer = undefined;
    countdown.textContent = "";
  }

  function openNext(automatic) {
    if (advancing) return;
    advancing = true;
    stopCountdown();
    overlay.hidden = true;
    if (inRoom) video.dispatchEvent(new CustomEvent("afime-next", { detail: automatic }));
    else if (personalNext instanceof HTMLFormElement) personalNext.requestSubmit();
    else personalNext?.click();
  }

  function updateNext() {
    overlay.hidden = !atEnd || !hasNext || advancing;
    const counting = !overlay.hidden && autoNext.checked && autoAllowed && !cancelled && !nextFailed;
    cancelNext.hidden = !counting;
    if (!counting) {
      stopCountdown();
      return;
    }
    if (countdownTimer !== undefined) return;
    const deadline = performance.now() + 7000;
    countdown.textContent = "Следующая серия через 7 сек.";
    countdownTimer = setInterval(() => {
      const seconds = Math.ceil((deadline - performance.now()) / 1000);
      if (seconds <= 0) openNext(true);
      else countdown.textContent = `Следующая серия через ${seconds} сек.`;
    }, 250);
  }

  autoNext.checked = !inRoom && player.preference("auto-next") === true;
  autoNext.addEventListener("change", () => {
    nextFailed = false;
    if (inRoom) video.dispatchEvent(new CustomEvent("afime-auto-next", { detail: autoNext.checked }));
    else {
      player.preference("auto-next", autoNext.checked);
      updateNext();
    }
  });
  overlay.querySelector("[data-open-next]").addEventListener("click", () => openNext(false));
  cancelNext.addEventListener("click", () => {
    cancelled = true;
    updateNext();
    if (inRoom) video.dispatchEvent(new Event("afime-cancel-next"));
  });
  video.addEventListener("afime-next-failed", () => {
    advancing = false;
    nextFailed = true;
    updateNext();
  });
  signal.addEventListener("abort", () => {
    clearTimeout(controlsTimer);
    clearTimeout(playbackClickTimer);
    stopCountdown();
  }, { once: true });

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
    seek.style.setProperty("--fill", (video.duration ? 100 * position / video.duration : 0) + "%");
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
    const target = output();
    if (target.volume > 0) lastVolume = target.volume;
    const muted = target.muted || target.volume === 0;
    volume.value = muted ? "0" : String(Math.round(target.volume * 100));
    volume.style.setProperty("--fill", volume.value + "%");
    menuVolume.value = volume.value;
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
    clearTimeout(playbackClickTimer);
    if (inRoom) video.dispatchEvent(new Event("afime-toggle"));
    else if (output().paused) output().play().catch(() => {});
    else output().pause();
  });
  const previewTime = document.createElement("span");
  previewTime.className = "seek-time";
  previewTime.hidden = true;
  const previewLabel = document.createElement("span");
  previewTime.append(previewLabel);
  controls.append(previewTime);
  const infoUrl = controls.querySelector("[data-quality-url]")?.dataset.qualityUrl;
  let bucket, timer, image;
  function clearFrame() {
    clearTimeout(timer);
    bucket = undefined;
    if (image) {
      image.onload = null;
      image.removeAttribute("src");
      image.remove();
      image = null;
    }
  }
  signal.addEventListener("abort", clearFrame);
  function showFrame(second) {
    if (!infoUrl || bucket === second || signal.aborted) return;
    clearFrame();
    bucket = second;
    timer = setTimeout(() => {
      image = new Image();
      image.alt = "";
      image.hidden = true;
      image.onload = () => { image.hidden = false; };
      previewTime.prepend(image);
      image.src = infoUrl.replace(/info$/, "preview/" + second + ".jpg");
    }, 400);
  }
  seek.addEventListener("pointermove", event => {
    if (!video.duration || !Number.isFinite(video.duration)) return;
    const rect = seek.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const seconds = Math.floor(Math.min(1, Math.max(0, x / rect.width)) * video.duration);
    showFrame(Math.floor(Math.min(seconds, video.duration - 0.001) / 5) * 5);
    previewLabel.textContent = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    const inset = Math.min(rect.width / 2, Math.max(45, Math.min(96, innerWidth * .12)) + 12);
    previewTime.style.left = seek.offsetLeft + Math.min(rect.width - inset, Math.max(inset, x)) + "px";
    previewTime.hidden = false;
  });
  for (const event of ["pointerleave", "pointercancel", "pointerup"]) {
    seek.addEventListener(event, () => { clearFrame(); previewTime.hidden = true; });
  }
  seek.addEventListener("pointerdown", () => { dragging = true; });
  seek.addEventListener("pointerup", () => { dragging = false; });
  seek.addEventListener("pointercancel", () => { dragging = false; });
  seek.addEventListener("input", () => updateClock(Number(seek.value)));
  seek.addEventListener("change", () => {
    dragging = false;
    const position = Number(seek.value);
    if (inRoom) video.dispatchEvent(new CustomEvent("afime-seek-to", { detail: position }));
    else output().currentTime = position;
  });

  sound.addEventListener("click", () => {
    if (output().muted || output().volume === 0) {
      if (output().volume === 0) output().volume = lastVolume;
      output().muted = false;
      if (inRoom && !video.afimeCast) video.dispatchEvent(new Event("afime-reconnect"));
    } else {
      output().muted = true;
    }
    updateVolume();
  });
  volume.addEventListener("input", () => {
    const level = Number(volume.value) / 100;
    output().volume = level;
    output().muted = level === 0;
    updateVolume();
    if (inRoom && !video.afimeCast && level > 0) video.dispatchEvent(new Event("afime-reconnect"));
  });
  const soundPreference = player.preference("sound");
  if (soundPreference) {
    if (Number.isFinite(soundPreference.volume) && soundPreference.volume > 0 && soundPreference.volume <= 1) {
      video.volume = soundPreference.volume;
    }
    if (typeof soundPreference.muted === "boolean") video.muted = soundPreference.muted;
  }
  video.addEventListener("volumechange", () => {
    updateVolume();
    player.preference("sound", { volume: lastVolume, muted: video.muted || video.volume === 0 });
  });
  updateVolume();

  const canExpand = document.fullscreenEnabled && theater.requestFullscreen;
  fullscreen.hidden = !(canExpand || video.webkitEnterFullscreen);
  function toggleFullscreen() {
    if (pipTransition || leavingPlayer) return;
    if (document.fullscreenElement === theater) document.exitFullscreen().catch(() => {});
    else if (video.webkitDisplayingFullscreen) video.webkitExitFullscreen?.();
    else if (canExpand) theater.requestFullscreen().catch(() => {});
    else video.webkitEnterFullscreen?.();
  }
  fullscreen.addEventListener("click", toggleFullscreen);
  const lockButton = controls.querySelector("[data-lock]");
  const unlock = document.createElement("button");
  unlock.type = "button";
  unlock.className = "unlock-video";
  unlock.textContent = "Разблокировать";
  unlock.hidden = true;
  theater.append(unlock);
  function lockTouches(locked) {
    menu.open = false;
    controls.inert = locked;
    unlock.hidden = !locked;
    theater.classList.toggle("touch-locked", locked);
    if (locked) {
      clearTimeout(playbackClickTimer);
      previousTap = undefined;
    } else showControls();
  }
  lockButton.onclick = () => lockTouches(true);
  unlock.onclick = () => lockTouches(false);
  video.addEventListener("ended", () => { if (!unlock.hidden) lockTouches(false); });
  let gesture;
  video.addEventListener("pointerdown", event => {
    if (event.pointerType !== "touch" || !event.isPrimary || document.fullscreenElement !== theater ||
        menu.open || video.afimeCast || !unlock.hidden) return;
    const rect = video.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width;
    if (x > .35 && x < .65) return;
    gesture = {x:event.clientX, y:event.clientY, height:rect.height, light:x < .5,
      initial:x < .5 ? Number(video.dataset.light || 1) : Number(volume.value) / 100};
    video.setPointerCapture(event.pointerId);
  });
  video.addEventListener("pointermove", event => {
    if (!gesture || !event.isPrimary || event.pointerType !== "touch") return;
    const dy = gesture.y - event.clientY;
    if (!gesture.moved && Math.abs(dy) < Math.max(14, Math.abs(event.clientX - gesture.x))) return;
    gesture.moved = true;
    clearTimeout(playbackClickTimer);
    previousTap = undefined;
    const level = Math.min(1, Math.max(gesture.light ? .2 : 0, gesture.initial + dy * 1.6 / gesture.height));
    if (gesture.light) {
      video.dataset.light = level;
      video.style.filter = "brightness(" + level + ")";
    } else {
      volume.value = Math.round(level * 100);
      volume.dispatchEvent(new Event("input"));
    }
    jump.style.left = "50%";
    jump.textContent = (gesture.light ? "Яркость " : "Звук ") + Math.round(level * 100) + "%";
    jump.style.opacity = "1";
  });
  function finishGesture() {
    gesture = undefined;
    jump.style.opacity = "";
  }
  video.addEventListener("pointercancel", finishGesture);
  const doubleTapDelay = 350;
  const touchClickWindow = 450;
  let previousTap;
  let lastTouch = -Infinity;
  video.addEventListener("click", event => {
    if (menu.open) return;
    const fromTouch = event.timeStamp - lastTouch < touchClickWindow;
    if (event.button !== 0 || (fromTouch ? !previousTap : event.detail > 1)) return;
    clearTimeout(playbackClickTimer);
    // Give a second click time to turn the gesture into a fullscreen toggle.
    playbackClickTimer = setTimeout(() => toggle.click(), fromTouch ? doubleTapDelay : 500);
  });
  video.addEventListener("dblclick", event => {
    // Some browsers emit a mouse double-click after two touch taps.
    if (event.timeStamp - lastTouch < touchClickWindow) return;
    clearTimeout(playbackClickTimer);
    event.preventDefault();
    toggleFullscreen();
  });
  video.addEventListener("pointerup", event => {
    if (event.pointerType !== "touch" || !event.isPrimary) return;
    lastTouch = event.timeStamp;
    const swiped = gesture?.moved;
    finishGesture();
    if (swiped || !unlock.hidden) return;
    if (previousTap && lastTouch - previousTap.time <= doubleTapDelay
        && Math.hypot(event.clientX - previousTap.x, event.clientY - previousTap.y) <= 24) {
      previousTap = undefined;
      clearTimeout(playbackClickTimer);
      const rect = video.getBoundingClientRect();
      const fraction = (event.clientX - rect.left) / rect.width;
      if (!inRoom && (fraction < .32 || fraction > .68) && Number.isFinite(video.duration)) {
        jump.textContent = fraction < .32 ? "−10 с" : "+10 с";
        jump.style.left = fraction < .32 ? "22%" : "78%";
        jump.animate([{opacity:1},{opacity:0}], {duration:700});
        output().currentTime = Math.max(0, Math.min(video.duration, output().currentTime + (fraction < .32 ? -10 : 10)));
        showControls();
      } else toggleFullscreen();
    } else {
      previousTap = { time: lastTouch, x: event.clientX, y: event.clientY };
    }
  });
  video.addEventListener("pointercancel", () => { previousTap = undefined; });
  function updateFullscreen() {
    const expanded = document.fullscreenElement === theater || video.webkitDisplayingFullscreen;
    lockButton.hidden = document.fullscreenElement !== theater || !navigator.maxTouchPoints;
    if (!expanded) {
      if (!unlock.hidden) lockTouches(false);
      finishGesture();
      video.style.filter = "";
      delete video.dataset.light;
    }
    setButtonState(fullscreen, expanded, expanded ? "Выйти из полноэкранного режима" : "На весь экран");
    showControls();
  }
  document.addEventListener("fullscreenchange", updateFullscreen, { signal });
  for (const event of ["webkitbeginfullscreen", "webkitendfullscreen"]) video.addEventListener(event, updateFullscreen);
  updateFullscreen();
  for (const event of ["pointermove", "pointerdown", "focusin"]) theater.addEventListener(event, showControls, { signal });
  for (const event of ["play", "pause", "ended"]) video.addEventListener(event, showControls);
  video.addEventListener("afime-cast-update", () => {
    updateVolume();
    showControls();
  });
  if (inRoom) {
    video.addEventListener("afime-controls-state", event => {
      const state = event.detail;
      updatePlayback(state);
      atEnd = state.atEnd;
      if (!atEnd) nextFailed = false;
      hasNext = state.hasNext;
      autoNext.checked = state.autoNext;
      autoAllowed = state.autoAllowed;
      cancelled = state.nextCancelled;
      updateNext();
    });
  } else {
    function updateLocalPlayback() {
      const target = output();
      updatePlayback({ paused: target.paused, position: target.currentTime });
      if (atEnd !== target.ended) {
        atEnd = target.ended;
        cancelled = false;
        nextFailed = false;
        updateNext();
      }
    }
    for (const event of ["afime-cast-update", "loadedmetadata", "emptied", "durationchange", "timeupdate", "play", "pause", "ended"]) {
      video.addEventListener(event, updateLocalPlayback);
    }
    updateLocalPlayback();
  }
  video.controls = false;
  controls.hidden = false;
})();
