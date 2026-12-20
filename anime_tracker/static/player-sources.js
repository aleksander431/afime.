(() => {
  const sources = document.querySelector("[data-release-filter]");
  if (!sources) return;
  const choices = sources.querySelector(".dub-choices");
  const releases = [...sources.querySelectorAll("[data-release-dubs]")];
  const selection = sources.querySelector("input[name=dub]");
  const csrf = sources.querySelector("input[name=csrfmiddlewaretoken]");
  const more = sources.querySelector("[data-more-details]");
  const status = sources.querySelector("[data-details-status]");
  let unavailable = false;

  let preferredFilter = selection.value;
  const quality = sources.querySelector("[data-quality-filter] select");
  const empty = sources.querySelector("[data-no-sources]");
  const formats = new Set(releases.map(item => item.dataset.quality).filter(Boolean));
  for (const format of formats) quality.add(new Option(format, format));
  quality.parentElement.hidden = !formats.size;
  quality.onchange = () => filter(preferredFilter);

  function filter(preferred) {
    const studio = preferred && releases.some(release => release.dataset.releaseDubs.split(" ").includes(preferred)) ? preferred : "";
    selection.value = studio;
    choices.querySelectorAll("[data-dub]").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.dub === studio));
    });
    releases.forEach(release => {
      release.hidden = (Boolean(studio) && !release.dataset.releaseDubs.split(" ").includes(studio))
        || (Boolean(quality.value) && release.dataset.quality !== quality.value);
    });
    empty.hidden = releases.some(release => !release.hidden);
    choices.hidden = choices.children.length < 2;
    if (!choices.hidden) sources.querySelector("[data-release-heading]").textContent = "Озвучки в раздачах";
  }

  function showStudios(release, studios) {
    release.dataset.releaseDubs = studios.map(studio => studio.key).join(" ");
    const labels = release.querySelector(".release-dubs");
    labels.textContent = studios.map(studio => studio.label).join(" · ");
    labels.hidden = !studios.length;
    for (const studio of studios) {
      if ([...choices.children].some(button => button.dataset.dub === studio.key)) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.dub = studio.key;
      button.textContent = studio.label;
      choices.append(button);
    }
  }

  filter(preferredFilter);
  choices.addEventListener("click", event => {
    const button = event.target.closest("[data-dub]");
    if (button) {
      preferredFilter = button.dataset.dub;
      filter(preferredFilter);
    }
  });

  const pending = () => releases.filter(release => release.hasAttribute("data-details-pending"));

  async function loadDetails(limit) {
    const selected = pending().slice(0, limit);
    if (!selected.length) return;
    more.hidden = true;
    status.hidden = false;
    status.textContent = "Проверяем описания RuTracker…";
    for (let offset = 0; offset < selected.length; offset += 2) {
      const batch = selected.slice(offset, offset + 2);
      const body = new URLSearchParams({csrfmiddlewaretoken: csrf.value});
      for (const release of batch) body.append("release", release.querySelector("button[name=release]").value);
      try {
        const response = await fetch(sources.dataset.detailsUrl, {method: "POST", body});
        if (!response.ok) throw new Error();
        const {releases: details} = await response.json();
        for (const release of batch) {
          const answer = details[release.querySelector("button[name=release]").value];
          if (answer) showStudios(release, answer.studios);
          if (!answer?.available) unavailable = true;
        }
        filter(preferredFilter);
      } catch {
        unavailable = true;
      } finally {
        for (const release of batch) release.removeAttribute("data-details-pending");
      }
    }
    status.textContent = unavailable ? "Часть описаний RuTracker сейчас недоступна." : "";
    status.hidden = !unavailable;
    more.hidden = !pending().length;
  }

  if (more) {
    more.addEventListener("click", () => loadDetails(4));
    loadDetails(4);
  }
})();
