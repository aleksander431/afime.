(() => {
  const retry = document.querySelector("[data-retry-source]");
  if (retry) {
    retry.requestSubmit();
    return;
  }
  const link = document.querySelector("[data-files-wait]");
  if (!link) return;
  const message = link.previousElementSibling;
  const started = performance.now();
  async function poll() {
    try {
      const response = await fetch(link.href, {
        headers: {"X-Afime-Poll": "1"}, redirect: "manual", signal: AbortSignal.timeout(12000),
      });
      if (response.status === 202) {
        message.textContent = "Получаем список файлов… " + Math.floor((performance.now() - started) / 1000) + " с";
        setTimeout(poll, 2000);
      } else {
        location.replace(link.href);
      }
    } catch {
      message.textContent = "Связь прервалась. Обновите список вручную.";
    }
  }
  setTimeout(poll, 2000);
})();
