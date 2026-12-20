(() => {
  if (window.isSecureContext && "serviceWorker" in navigator) {
    navigator.serviceWorker.register("/offline-worker.js").catch(error => console.warn(error));
  }

  const panel = document.querySelector("[data-install-panel]");
  if (!panel) return;
  if (matchMedia("(display-mode: standalone)").matches || navigator.standalone) {
    panel.hidden = true;
    return;
  }
  const help = panel.querySelector("[data-install-help]");
  const button = panel.querySelector("[data-install]");
  if (!window.isSecureContext) {
    help.textContent = "Для установки откройте afime по HTTPS на телефоне.";
    return;
  }
  window.addEventListener("appinstalled", () => { panel.hidden = true; });
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    button.hidden = false;
    help.hidden = true;
    button.onclick = async () => {
      button.hidden = true;
      help.hidden = false;
      await event.prompt();
      await event.userChoice;
    };
  });
})();
