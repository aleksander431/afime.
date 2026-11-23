(() => {
  const grid = document.getElementById("airing-grid");
  const cards = Array.from(grid.children);

  function fitRows() {
    const columns = getComputedStyle(grid).gridTemplateColumns.split(/\s+/).length;
    const visible = cards.length - cards.length % columns || cards.length;
    cards.forEach((card, index) => {
      card.hidden = index >= visible;
    });
  }

  fitRows();
  new ResizeObserver(fitRows).observe(grid);
})();
