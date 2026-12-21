(() => {
  const theater = document.querySelector(".player-theater");
  if (!theater) return;
  let lifetime = new AbortController();
  let changing = false;

  function preference(key, value) {
    try {
      if (arguments.length === 2) localStorage.setItem(`afime.player.${key}`, JSON.stringify(value));
      else return JSON.parse(localStorage.getItem(`afime.player.${key}`));
    } catch {
      // Playback still works when the browser disables storage.
    }
    return null;
  }

  function message(text) {
    const status = theater.querySelector("[data-player-message]");
    if (!status) return;
    status.textContent = text;
    status.hidden = !text;
  }

  function loadScript(source) {
    if (source.hasAttribute("data-player-library") && window.Hls) return;
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = source.src;
      script.onload = () => { script.remove(); resolve(); };
      script.onerror = () => { script.remove(); reject(new Error("Player script unavailable")); };
      document.head.append(script);
    });
  }

  async function openResponse(response, { keepRoom = false, autoplay = false } = {}) {
    if (!response.ok || new URL(response.url).origin !== location.origin) throw new Error("Playback unavailable");
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const incoming = page.querySelector(".player-theater");
    if (!incoming) {
      location.assign(response.url);
      return null;
    }
    const screen = theater.parentElement;
    const newScreen = incoming.parentElement;
    const scripts = [...newScreen.querySelectorAll("script[data-player-module]")];
    const heading = document.querySelector(".watch-heading");
    const newHeading = page.querySelector(".watch-heading");
    const sidebar = document.querySelector(".watch-sidebar");
    const newSidebar = page.querySelector(".watch-sidebar");
    if (!keepRoom && newSidebar) scripts.push(...newSidebar.querySelectorAll("script[data-player-module]"));

    const oldVideo = theater.querySelector("video");
    await oldVideo.afimeClosePip?.(true);
    oldVideo.dispatchEvent(new Event("afime-before-switch"));
    lifetime.abort();
    lifetime = new AbortController();
    oldVideo.removeAttribute("src");
    oldVideo.load();
    theater.removeAttribute("data-controls-hidden");
    theater.className = incoming.className;
    theater.replaceChildren(...incoming.childNodes);
    for (const child of [...screen.childNodes]) {
      if (child !== theater) child.remove();
    }
    screen.append(...[...newScreen.childNodes].filter(child => child !== incoming));
    if (heading && newHeading) heading.replaceWith(newHeading);
    if (!keepRoom && sidebar && newSidebar) sidebar.replaceWith(newSidebar);
    document.title = page.title;
    if (!keepRoom && response.url !== location.href) history.pushState(null, "", response.url);

    for (const script of scripts) await loadScript(script);
    if (autoplay) {
      const video = theater.querySelector("video");
      const start = () => { if (!video.afimeCast) video.play().catch(() => {}); };
      if (video.readyState >= 3) start();
      else video.addEventListener("canplay", start, { once: true, signal: lifetime.signal });
    }
    return page;
  }

  async function openNext(url, options) {
    if (changing) return;
    changing = true;
    message("Открываем следующую серию…");
    try {
      await openResponse(await fetch(url, { ...options, signal: AbortSignal.timeout(20000) }), { autoplay: true });
    } catch {
      message("Не удалось открыть следующую серию. Попробуйте ещё раз.");
      theater.querySelector("video").dispatchEvent(new Event("afime-next-failed"));
    } finally {
      changing = false;
    }
  }

  window.afimePlayer = { get signal() { return lifetime.signal; }, preference, openResponse, message };
  document.addEventListener("click", event => {
    const link = event.target.closest("a[data-player-next]");
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openNext(link.href);
  });
  document.addEventListener("submit", event => {
    if (event.target.matches("form[data-share-video]")) {
      const video = theater.querySelector("video");
      if (video.readyState >= 1 && Number.isFinite(video.currentTime) && !video.dataset.reloading) {
        event.target.elements.position.value = String((video.afimeCast || video).currentTime);
      }
      return;
    }
    if (!event.target.matches("form[data-player-next]")) return;
    event.preventDefault();
    openNext(event.target.action, { method: "POST", body: new FormData(event.target, event.submitter) });
  });
  window.addEventListener("popstate", () => location.reload());
})();
