(() => {
  "use strict";

  const video = document.querySelector("#mkv-video");
  const status = document.querySelector("#mkv-status");
  const audioSelect = document.querySelector("#mkv-audio");
  const subtitleSelect = document.querySelector("#mkv-subtitles");
  const retryButton = document.querySelector("#mkv-retry");
  const directButton = document.querySelector("#mkv-direct");
  const previousSource = document.querySelector("#player-previous-source");
  const player = window.afimePlayer;
  const { signal } = player;
  const feedback = player.playbackFeedback(video, status, retryButton);
  const trackKey = video.dataset.trackScope ? `tracks.${video.dataset.trackScope}` : "";
  const preferences = (trackKey && player.preference(trackKey)) || {};
  const nativeTracks = () => Array.from(video.textTracks).filter(
    track => track.kind === "subtitles" || track.kind === "captions"
  );
  const languages = typeof Intl.DisplayNames === "function"
    ? new Intl.DisplayNames(["ru"], { type: "language", fallback: "code" })
    : null;
  let hls;
  let usingNative = false;
  let subtitle = -1;
  let audioTracks = [];
  let subtitleTracks = [];
  let source;
  let attempt = 0;
  let waitTimer;
  let trackRequest;
  const loadPolicy = (firstByte, total) => ({
    default: {
      maxTimeToFirstByteMs: firstByte,
      maxLoadTimeMs: total,
      timeoutRetry: null,
      errorRetry: { maxNumRetry: 1, retryDelayMs: 750, maxRetryDelayMs: 750 },
    },
  });
  const timing = {
    mkv: { start: 42000, wait: 38000, manifest: loadPolicy(37000, 40000), fragment: loadPolicy(32000, 36000) },
    mka: { start: 160000, wait: 72000, manifest: loadPolicy(87000, 90000), fragment: loadPolicy(67000, 70000) },
  };

  function languageName(language) {
    if (!language || language === "und") return "";
    try {
      return languages?.of(language) || language;
    } catch {
      return language;
    }
  }

  function trackIdentity(track) {
    return {
      title: (track.title || track.name || track.label || "").trim().toLowerCase(),
      language: (track.language || track.lang || "").toLowerCase(),
      studios: track.dubs || [],
    };
  }

  function preferredTrack(tracks, saved, matchLanguage = true) {
    if (!saved) return -1;
    const identities = tracks.map(trackIdentity);
    for (const matches of [
      track => saved.title && track.title === saved.title && track.language === saved.language,
      track => track.studios.some(studio => saved.studios?.includes(studio)),
      track => matchLanguage && saved.language && saved.language !== "und" && track.language === saved.language,
    ]) {
      const indices = identities.map((track, index) => matches(track) ? index : -1).filter(index => index >= 0);
      if (indices.length === 1) return indices[0];
    }
    return -1;
  }

  function showFailure(text) {
    feedback("error", text);
    directButton.hidden = false;
    if (previousSource) previousSource.hidden = false;
  }

  function selectSubtitle() {
    subtitle = Number(subtitleSelect.value);
    if (hls) {
      if (hls.subtitleTrack !== subtitle) hls.subtitleTrack = subtitle;
      hls.subtitleDisplay = subtitle >= 0;
    } else if (usingNative) {
      nativeTracks().forEach((track, index) => {
        track.mode = index === subtitle ? "showing" : "disabled";
      });
    }
  }

  function showSubtitles(tracks) {
    subtitleTracks = tracks;
    subtitleSelect.replaceChildren(new Option("Выкл.", "-1"));
    tracks.forEach((track, index) => {
      const label = track.name || track.label || languageName(track.lang || track.language);
      subtitleSelect.add(new Option(label || `Дорожка ${index + 1}`, index));
    });
    subtitleSelect.parentElement.hidden = !tracks.length;
    if (tracks.length) {
      subtitleSelect.value = preferences.subtitle === undefined
        ? (subtitle < tracks.length ? subtitle : -1)
        : preferredTrack(tracks, preferences.subtitle);
      selectSubtitle();
    }
  }

  function currentPlayback() {
    if (!source) return { position: Number(video.dataset.resumeAt), resume: false };
    if (source.failed) return { position: source.position, resume: source.resume };
    return {
      position: source.seekPosition ?? (source.ready ? video.currentTime : source.position),
      resume: !video.paused || (!source.ready && source.resume),
    };
  }

  function stopWaiting() {
    clearTimeout(waitTimer);
    waitTimer = undefined;
  }

  function waitForVideo(text, failure, timeout) {
    if (!source || source.failed) return;
    const current = source;
    current.failure = failure;
    if (current.recovering) feedback("reconnecting", `Восстанавливаем видео с выбранной позиции. ${text}`);
    else feedback("loading", text);
    waitTimer ??= setTimeout(() => streamFailed(current), timeout);
  }

  function streamFailed(current, reason) {
    if (!current || source !== current || current.failed) return;
    const { position, resume } = currentPlayback();
    if (current.useHls && !current.retried) {
      playSource(position, resume, true, { retried: true, recovering: true });
      return;
    }
    Object.assign(current, { failed: true, position, resume });
    stopWaiting();
    hls?.stopLoad();
    showFailure(reason || current.failure || "Видео не загрузилось.");
    directButton.hidden = !current.useHls;
  }

  function playSource(position, resume, useHls, { retried = false, recovering = false } = {}) {
    stopWaiting();
    source = undefined;
    video.dataset.reloading = "true";
    video.onloadedmetadata = null;
    if (hls) {
      hls.destroy();
      hls = undefined;
    }
    video.removeAttribute("src");
    video.load();
    const external = useHls && audioSelect.value.startsWith("mka-");
    const limits = external ? timing.mka : timing.mkv;
    const current = { position, resume, useHls, external, limits, retried, recovering, ready: false, failed: false };
    source = current;
    usingNative = useHls && !window.Hls?.isSupported();
    subtitleSelect.parentElement.hidden = true;
    directButton.hidden = true;
    if (previousSource) previousSource.hidden = true;
    if (video.dataset.transcode && useHls) {
      waitForVideo("Готовим видео в выбранном качестве…", "Не удалось изменить качество. Выберите оригинал.", limits.start);
    } else if (external) {
      waitForVideo("Готовим поток с внешней озвучкой MKA…", "Не удалось подготовить поток с внешней озвучкой MKA.", limits.start);
    } else if (useHls) {
      waitForVideo("Готовим поток MKV…", "TorrServer не смог подготовить поток MKV.", limits.start);
    } else {
      waitForVideo("Ждём исходное видео от TorrServer…", "Браузер не смог получить или открыть исходное видео.", limits.start);
    }

    video.onloadedmetadata = () => {
      if (usingNative) showSubtitles(nativeTracks());
      if ((!useHls || usingNative) && position > 0) {
        video.currentTime = Number.isFinite(video.duration) ? Math.min(position, video.duration) : position;
      }
      if (resume) video.play().catch(() => {});
    };

    let url = video.dataset.direct;
    if (useHls) {
      const retryPath = attempt ? `retry/${attempt}/` : "";
      attempt++;
      url = video.dataset.transcode || video.dataset.master.replace("/0/master.m3u8", `/${audioSelect.value}/${retryPath}master.m3u8`);
    }
    if (useHls && !usingNative) {
      hls = new Hls({
        startPosition: position,
        maxMaxBufferLength: 30,
        backBufferLength: 60,
        manifestLoadPolicy: limits.manifest,
        fragLoadPolicy: limits.fragment,
      });
      hls.on(Hls.Events.SUBTITLE_TRACKS_UPDATED, () => {
        // Hls.js sets its initial selection and creates text tracks after this event.
        queueMicrotask(() => {
          if (source === current && !current.failed) showSubtitles(hls.subtitleTracks);
        });
      });
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        if (source === current && !current.ready) {
          waitForVideo("Ждём первый фрагмент видео от TorrServer…", "TorrServer не отдал первый фрагмент видео.", limits.start);
        }
      });
      hls.on(Hls.Events.ERROR, (_, data) => {
        if (!data.fatal) return;
        const reason = data.type === Hls.ErrorTypes.MEDIA_ERROR ? "Браузер не смог обработать поток видео." : "";
        queueMicrotask(() => streamFailed(current, reason));
      });
      hls.loadSource(url);
      hls.attachMedia(video);
    } else {
      video.src = url;
    }
  }

  function videoReady() {
    if (!source || source.failed || video.seeking || (video.readyState < 3 && !video.ended)) return;
    source.ready = true;
    source.recovering = false;
    source.seekPosition = undefined;
    source.recoveredAt ??= video.currentTime;
    delete video.dataset.reloading;
    stopWaiting();
    feedback("ready");
  }

  video.addEventListener("afime-quality", () => {
    if (!source) return;
    const { position, resume } = currentPlayback();
    audioSelect.parentElement.hidden = audioTracks.length < 2;
    playSource(position, resume, true);
  });
  audioSelect.addEventListener("change", () => {
    const { position, resume } = currentPlayback();
    const track = audioTracks.find(item => String(item.id) === audioSelect.value);
    if (track && trackKey) {
      preferences.audio = trackIdentity(track);
      player.preference(trackKey, preferences);
    }
    playSource(position, resume, true);
    const form = document.querySelector("#playback-progress");
    if (!form?.dataset.dubUrl || track?.dubs?.length !== 1) return;
    const data = new URLSearchParams(new FormData(form));
    data.set("dub", track.dubs[0]);
    fetch(form.dataset.dubUrl, { method: "POST", body: data, keepalive: true }).catch(() => {});
  });
  subtitleSelect.addEventListener("change", () => {
    selectSubtitle();
    if (trackKey) {
      preferences.subtitle = subtitleTracks[subtitle] ? trackIdentity(subtitleTracks[subtitle]) : null;
      player.preference(trackKey, preferences);
    }
  });
  retryButton.addEventListener("click", () => {
    if (!source) {
      loadTracks();
      return;
    }
    const { position, resume } = currentPlayback();
    playSource(position, resume, source.useHls, { recovering: true });
  });
  video.addEventListener("afime-retry", event => {
    if (source) playSource(event.detail.position, event.detail.resume, source.useHls, { recovering: true });
    else loadTracks();
  });
  directButton.addEventListener("click", () => {
    audioSelect.parentElement.hidden = true;
    const { position, resume } = currentPlayback();
    video.dispatchEvent(new Event("afime-original"));
    playSource(position, resume, false);
  });
  video.addEventListener("error", () => {
    if (!video.error) return;
    const reason = video.error.code === MediaError.MEDIA_ERR_DECODE ? "Браузер не смог декодировать видео." : "";
    streamFailed(source, reason);
  });
  for (const event of ["playing", "canplay", "seeked"]) video.addEventListener(event, videoReady);
  video.addEventListener("seeking", () => {
    if (!source?.ready || source.failed) return;
    source.seekPosition = video.currentTime;
    source.recoveredAt = undefined;
    stopWaiting();
    const text = source.external ? "Готовим видео и внешнюю озвучку для выбранной позиции…" : "Ждём данные после перемотки…";
    waitForVideo(text, "TorrServer не отдал данные после перемотки.", source.limits.wait);
  });
  video.addEventListener("timeupdate", () => {
    if (!source?.retried || !source.ready || source.failed || video.seeking || video.paused) return;
    if (video.currentTime - source.recoveredAt >= 3) source.retried = false;
  });
  for (const event of ["waiting", "stalled"]) {
    video.addEventListener(event, () => {
      if (source?.ready && !video.paused && !video.seeking && waitTimer === undefined) {
        waitForVideo("Ждём следующую часть видео от TorrServer…", "TorrServer не отдал следующую часть видео.", source.limits.wait);
      }
    });
  }
  video.addEventListener("pause", () => {
    if (source?.ready && !video.seeking && !source.failed) {
      stopWaiting();
      feedback("ready");
    }
  });
  video.textTracks.addEventListener("addtrack", () => {
    if (usingNative) showSubtitles(nativeTracks());
  });
  function dispose() {
    stopWaiting();
    trackRequest?.abort();
    source = undefined;
    hls?.destroy();
  }
  window.addEventListener("pagehide", event => { if (!event.persisted) dispose(); }, { signal });
  signal.addEventListener("abort", dispose, { once: true });

  async function loadTracks() {
    if (!window.Hls?.isSupported() && !video.canPlayType("application/vnd.apple.mpegurl")) {
      showFailure("Этот браузер не поддерживает переключение дорожек MKV.");
      return;
    }
    trackRequest?.abort();
    const controller = new AbortController();
    trackRequest = controller;
    feedback("loading", "Читаем дорожки MKV…");
    try {
      const response = await fetch(video.dataset.tracks, {
        signal: AbortSignal.any([signal, controller.signal, AbortSignal.timeout(40000)]),
      });
      if (!response.ok) throw new Error();
      const { audio } = await response.json();
      if (signal.aborted || controller.signal.aborted) return;
      audioTracks = audio;
      audio.forEach((track, index) => {
        const name = [track.title, languageName(track.language)].filter(Boolean).join(" · ");
        audioSelect.add(new Option(name || `Дорожка ${index + 1}`, track.id));
      });
      if (!audio.length) audioSelect.add(new Option("По умолчанию", 0));
      audioSelect.parentElement.hidden = audio.length < 2;
      const saved = preferredTrack(audio, preferences.audio, false);
      const preferred = audio[saved] || audio.find(track => track.dubs?.includes(video.dataset.preferredDub))
        || audio[preferredTrack(audio, preferences.audio)];
      if (preferred) audioSelect.value = preferred.id;
      video.dispatchEvent(new Event("afime-audio-ready"));
      playSource(Number(video.dataset.resumeAt), false, true);
    } catch {
      if (signal.aborted || controller.signal.aborted) return;
      audioSelect.add(new Option("По умолчанию", 0));
      video.dispatchEvent(new Event("afime-audio-ready"));
      playSource(Number(video.dataset.resumeAt), false, true);
    }
  }
  loadTracks();
})();
