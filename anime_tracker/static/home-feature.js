(() => {
  const carousel = document.querySelector("[data-home-feature]");
  const slides = [...carousel.querySelectorAll("[data-feature-slide]")];
  const controls = carousel.querySelector("[data-feature-controls]");
  const count = controls.querySelector("[data-feature-count]");
  const announcement = controls.querySelector("[data-feature-announcement]");
  let index = 0;

  function show(step) {
    const previous = slides[index];
    previous.inert = true;
    previous.querySelector("h1").removeAttribute("id");
    index = (index + step + slides.length) % slides.length;
    const current = slides[index];
    current.inert = false;
    const title = current.querySelector("h1");
    title.id = "home-title";
    count.textContent = `${index + 1} / ${slides.length}`;
    announcement.textContent = `${title.textContent}. ${index + 1} из ${slides.length}.`;
  }

  controls.addEventListener("click", event => {
    const step = event.target.closest("[data-feature-step]");
    if (step) show(Number(step.dataset.featureStep));
  });
  controls.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    show(step);
  });
  controls.hidden = false;
})();
