(() => {
  const player = window.afimePlayer;
  player.playbackFeedback = (video, label, retry) => {
    const { signal } = player;
    let timer;
    function delayRetry() {
      clearTimeout(timer);
      retry.hidden = true;
      timer = setTimeout(() => { retry.hidden = false; }, 8000);
    }
    retry.addEventListener("click", delayRetry, { signal });
    signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

    return (state, text = "") => {
      label.textContent = text;
      label.hidden = !text;
      if (video.dataset.playbackState === state) return;
      video.dataset.playbackState = state;
      if (state === "loading" || state === "reconnecting") delayRetry();
      else {
        clearTimeout(timer);
        retry.hidden = state !== "error";
      }
      video.dispatchEvent(new Event("afime-playback-state"));
    };
  };
})();
