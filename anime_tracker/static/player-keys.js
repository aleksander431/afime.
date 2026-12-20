(() => {
  const video = document.querySelector(".player-theater video");
  if (!video) return;

  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return;
    const target = event.target;
    if (target instanceof HTMLElement && (target.isContentEditable
      || (target.matches("input, textarea, select") && !target.hasAttribute("data-player-seek")))) return;
    const shortcut = { Space: "#video-toggle", KeyM: "#video-sound", KeyF: "#video-fullscreen" }[event.code];
    if (shortcut && !event.repeat && !(event.code === "Space" && target instanceof HTMLElement
      && target.closest("button, a, summary, input"))) {
      const button = document.querySelector(shortcut);
      if (button && !button.disabled && !button.hidden) {
        event.preventDefault();
        button.click();
      }
      return;
    }

    const direction = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    if (!direction || !Number.isFinite(video.duration) || video.dataset.reloading) return;
    event.preventDefault();
    const offset = direction * 10;
    if (video.hasAttribute("data-room-player")) {
      video.dispatchEvent(new CustomEvent("afime-seek-by", { detail: offset }));
    } else {
      const target = video.afimeCast || video;
      target.currentTime = Math.max(0, Math.min(video.duration, target.currentTime + offset));
    }
  }, { capture: true, signal: window.afimePlayer.signal });
})();
