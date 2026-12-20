// Keep all account pages and video streams out of offline storage.
self.addEventListener("fetch", event => {
  if (event.request.mode !== "navigate" || event.request.method !== "GET") return;
  event.respondWith(fetch(event.request).catch(() => new Response(
    '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<title>afime · Нет подключения</title><body style="background:#11191c;color:#edf5f3;font:1.2rem system-ui;padding:8vw">' +
    '<h1>afime</h1><p>Не удалось подключиться к домашнему серверу.</p>' +
    '<a style="color:#9ce6cb" href="">Повторить</a></body></html>',
    {status:503, headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store"}}
  )));
});
