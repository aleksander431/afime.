class HorizontalStrip extends HTMLElement {
  connectedCallback() {
    const track = this.firstElementChild;
    const compact = this.hasAttribute("compact");
    const arrow = direction => {
      const button = document.createElement("button");
      button.type = "button";
      button.hidden = true;
      button.className = "strip-arrow " + (direction < 0 ? "strip-back" : "strip-forward");
      button.setAttribute("aria-label", direction < 0 ? "Прокрутить влево" : "Прокрутить вправо");
      button.onclick = () => {
        const step = track.firstElementChild?.getBoundingClientRect().width
          + (parseFloat(getComputedStyle(track).columnGap) || 0);
        const distance = compact || !step ? track.clientWidth * .75
          : step * Math.max(1, Math.floor(track.clientWidth / step));
        track.scrollBy({
          left: direction * distance,
          behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
        });
      };
      this.append(button);
      return button;
    };
    const back = arrow(-1);
    const forward = arrow(1);
    const update = () => {
      const end = track.scrollWidth - track.clientWidth;
      const focused = document.activeElement;
      back.hidden = !track.clientWidth || track.scrollLeft <= 1;
      forward.hidden = !track.clientWidth || track.scrollLeft >= end - 1;
      if (focused === back && back.hidden && !forward.hidden) forward.focus({preventScroll: true});
      if (focused === forward && forward.hidden && !back.hidden) back.focus({preventScroll: true});
    };
    function reveal(event) {
      const target = event.target;
      if (target === track || !target.matches(":focus-visible")) return;
      // Move the row only. A nested action belongs to the whole card.
      const item = target.closest("li") || target;
      const rect = item.getBoundingClientRect();
      const bounds = track.getBoundingClientRect();
      if (rect.left < bounds.left || rect.right > bounds.right) {
        track.scrollBy({left: rect.left - bounds.left + (rect.width - bounds.width) / 2,
          behavior: "instant"});
      }
    }
    track.addEventListener("focusin", reveal);
    const resize = new ResizeObserver(update);
    resize.observe(track);
    const changes = new MutationObserver(update);
    changes.observe(track, { childList: true, subtree: true, characterData: true });
    track.addEventListener("scroll", update, { passive: true });
    update();
    this.cleanup = () => {
      track.removeEventListener("focusin", reveal);
      resize.disconnect();
      changes.disconnect();
      track.removeEventListener("scroll", update);
      back.remove();
      forward.remove();
    };
  }

  disconnectedCallback() {
    this.cleanup?.();
  }
}

customElements.define("afime-strip", HorizontalStrip);
