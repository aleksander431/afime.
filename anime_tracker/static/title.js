(() => {
  const scene = document.querySelector(".title-scene");
  if (scene) {
    scene.addEventListener("error", () => scene.remove());
    if (scene.complete && !scene.naturalWidth) scene.remove();
  }
  const text = document.querySelector("#title-description");
  const toggle = document.querySelector(".description-toggle");
  if (text && toggle) {
    function measure() {
      if (toggle.getAttribute("aria-expanded") === "true") return;
      text.classList.add("collapsed");
      toggle.hidden = text.scrollHeight <= text.clientHeight + 1;
      if (toggle.hidden) text.classList.remove("collapsed");
    }
    toggle.onclick = () => {
      const collapsed = text.classList.toggle("collapsed");
      toggle.setAttribute("aria-expanded", String(!collapsed));
      toggle.textContent = collapsed ? "Подробнее" : "Свернуть";
    };
    measure();
    window.addEventListener("resize", measure);
  }
  const nav = document.querySelector(".title-overview nav");
  function selectLink() {
    if (!nav) return;
    const links = [...nav.querySelectorAll("a")];
    const selected = links.find(link => link.hash === location.hash) || links[0];
    for (const link of links) {
      if (link === selected) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    }
  }
  selectLink();
  window.addEventListener("hashchange", selectLink);
  const timer = document.querySelector("[data-countdown-to]");
  if (!timer) return;
  const target = Date.parse(timer.dataset.countdownTo);
  function tick() {
    const minutes = Math.ceil((target - Date.now()) / 60000);
    if (minutes <= 0) {
      timer.textContent = "Ждём подтверждения выхода";
      clearInterval(interval);
      return;
    }
    const days = Math.floor(minutes / 1440);
    const hours = Math.floor(minutes / 60) % 24;
    const parts = [days && days + " дн.", hours && hours + " ч", minutes % 60 && minutes % 60 + " мин"];
    timer.textContent = "Через " + parts.filter(Boolean).join(" ");
  }
  const interval = setInterval(tick, 60000);
  tick();
})();
