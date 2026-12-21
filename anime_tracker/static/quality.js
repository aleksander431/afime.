(() => {
  const video = document.querySelector(".player-theater video");
  const select = document.querySelector("[data-quality-url]");
  if (!select || !video || !(window.Hls?.isSupported() || video.canPlayType("application/vnd.apple.mpegurl"))) return;
  const player = window.afimePlayer;
  const audio = document.querySelector("#mkv-audio");
  const url = select.dataset.qualityUrl;
  const saved = player.preference("quality");
  const settings = select.closest("details");
  let loading = false;
  const adapt = document.querySelector("[data-adapt]");
  if (adapt) {
    adapt.checked = player.preference("adapt") === true;
    adapt.onchange = () => player.preference("adapt", adapt.checked);
    let stalls = [];
    let pending;
    let switched = false;
    function eligible() {
      return adapt.checked && !switched && !select.value && !video.afimeCast && !video.paused &&
        !video.seeking && video.currentTime > 3 && !video.dataset.reloading && !player.signal.aborted &&
        !document.pictureInPictureElement;
    }
    video.addEventListener("waiting", () => {
      if (!eligible() || pending) return;
      pending = setTimeout(async () => {
        pending = undefined;
        if (!eligible() || video.readyState >= 3) return;
        const now = performance.now();
        stalls = stalls.filter(time => now - time < 60000);
        stalls.push(now);
        if (stalls.length < 3) return;
        await discover();
        if (!eligible() || !select.querySelector('option[value="auto"]')) return;
        switched = true;
        select.value = "auto";
        setSource();
        video.dispatchEvent(new Event("afime-quality"));
      }, 1500);
    });
    function resetWait() {
      clearTimeout(pending);
      pending = undefined;
    }
    for (const event of ["playing", "seeking", "pause"]) video.addEventListener(event, resetWait);
    player.signal.addEventListener("abort", resetWait, {once:true});
  }

  function setSource() {
    video.dataset.quality = select.value;
    video.dataset.transcode = select.value
      ? url.replace(/0\/info$/, (audio?.value || "0") + "/" + select.value + "/master.m3u8")
      : "";
  }

  function choose() {
    setSource();
    player.preference("quality", select.value);
    video.dispatchEvent(new Event("afime-quality"));
  }

  async function discover() {
    if (loading || select.options.length > 1) return;
    loading = true;
    select.parentElement.hidden = false;
    select.disabled = true;
    select.title = "";
    select.options[0].text = "Проверяем…";
    try {
      const response = await fetch(url, {signal: player.signal});
      if (!response.ok) throw new Error();
      const {levels, height} = await response.json();
      const sizes = Object.keys(levels).reverse();
      select.options[0].text = "Оригинал";
      select.options[0].title = height + "p";
      if (!sizes.length) return;
      select.add(new Option("Авто", "auto"));
      for (const h of sizes) {
        const rate = (levels[h] / 1000).toLocaleString("ru");
        select.add(new Option(h + "p · " + rate + " Мбит/с", h));
      }
      select.disabled = false;
      if (adapt) adapt.parentElement.hidden = false;
      if (player.signal.aborted) return;
      if (saved && !video.afimeCast) {
        select.value = saved === "auto" || sizes.includes(saved) ? saved : sizes[0];
        setSource();
        video.dispatchEvent(new Event("afime-quality"));
      }
    } catch {
      select.options[0].text = "Оригинал";
      select.title = "Не удалось получить варианты качества. Откройте настройки ещё раз.";
    } finally {
      loading = false;
    }
  }

  // Rebuild the URL before the MKV player reacts to a different soundtrack.
  audio?.addEventListener("change", setSource, true);
  video.addEventListener("afime-audio-ready", setSource);
  video.addEventListener("afime-original", () => {
    select.value = "";
    setSource();
    player.preference("quality", "");
  });
  select.addEventListener("change", choose);
  settings.addEventListener("toggle", () => { if (settings.open) discover(); });
  if (saved) discover();
})();
