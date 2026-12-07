(() => {
  const video = document.querySelector(".player-theater video");
  if (!video) return;

  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return;
    const direction = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    if (!direction || !Number.isFinite(video.duration) || video.dataset.reloading) return;
    const target = event.target;
    if (target instanceof HTMLElement && (target.isContentEditable
      || (target.matches("input, textarea, select") && !target.hasAttribute("data-player-seek")))) return;

    event.preventDefault();
    const offset = direction * 10;
    if (video.hasAttribute("data-room-player")) {
      video.dispatchEvent(new CustomEvent("afime-seek-by", { detail: offset }));
    } else {
      video.currentTime = Math.max(0, Math.min(video.duration, video.currentTime + offset));
    }
  }, { capture: true });
})();
