// Keep fields in their form and in the fullscreen subtree while the dialog is open.
window.afimeSheet = function (panel, title, query, signal) {
  if (!panel || !window.HTMLDialogElement) return;
  const details = panel.closest("details");
  const narrow = matchMedia(query);
  const sheet = document.createElement("dialog");
  sheet.className = "mobile-sheet";
  sheet.setAttribute("aria-label", title);
  const heading = document.createElement("header");
  heading.textContent = title;
  const close = document.createElement("button");
  close.type = "button";
  close.setAttribute("aria-label", "Закрыть");
  close.textContent = "×";
  heading.append(close);
  sheet.append(heading);
  function dismiss() {
    if (!sheet.isConnected) return;
    sheet.close();
    sheet.replaceWith(panel);
  }
  function update() {
    if (details.open && narrow.matches) {
      if (sheet.open) return;
      panel.replaceWith(sheet);
      sheet.append(panel);
      sheet.showModal();
    } else dismiss();
  }
  function finish() {
    details.open = false;
    dismiss();
    details.querySelector("summary").focus({preventScroll:true});
  }
  close.onclick = finish;
  sheet.oncancel = finish;
  sheet.onclick = event => {
    if (event.target === sheet && event.clientY < sheet.getBoundingClientRect().top) finish();
  };
  details.addEventListener("toggle", update, {signal});
  narrow.addEventListener("change", update, {signal});
  signal?.addEventListener("abort", dismiss, {once:true});
};
