# Перенос afime на Ubuntu

Для переноса нужен архив afime с исходниками, файлом `.env` и тремя резервными копиями в каталоге `backups`. Архив содержит данные аккаунтов и ключи сервисов. Передавай его по SSH и храни в каталоге, доступном только тебе.

## Подготовка сервера

Установи Docker Engine с Compose v2, если их ещё нет. Команды ниже предполагают, что у твоего пользователя есть доступ к Docker. [Установка Docker на Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

```bash
docker version
docker compose version
```

Распакуй переданный архив в новый каталог. Замени `ИМЯ_АРХИВА.tar.gz` на имя своего файла.

```bash
umask 077
mkdir ~/afime
tar -xzf ~/ИМЯ_АРХИВА.tar.gz -C ~/afime
cd ~/afime
chmod 600 .env
```

Для первой проверки по SSH оставь `APP_BIND=127.0.0.1` и добавь `127.0.0.1` в `DJANGO_ALLOWED_HOSTS`. По умолчанию приложение использует порт 8000.

## Восстановление данных

Используй новый проект Compose с пустыми томами. Замени `afime` во всех командах ниже, если такое имя проекта уже занято на сервере. Выполняй команды по порядку и остановись, если какая-то завершилась с ошибкой.

```bash
docker compose -p afime --profile rutracker config --quiet
docker compose -p afime --profile rutracker build
docker compose -p afime up -d --wait db
docker compose -p afime exec -T db sh -ec '
  pg_restore --no-owner --no-privileges --single-transaction --exit-on-error \
    -U "$POSTGRES_USER" -d "$POSTGRES_DB"
' < backups/postgres.dump

docker compose -p afime run --rm --no-deps -T --user root --entrypoint sh jacred \
  -ec 'tar -xzpf - -C /app' < backups/jacred.tar.gz
docker compose -p afime run --rm --no-deps -T --user root --entrypoint sh torrserver \
  -ec 'tar -xzpf - -C /opt/ts' < backups/torrserver.tar.gz

docker compose -p afime --profile rutracker up -d --wait --wait-timeout 120
docker compose -p afime --profile rutracker ps
```

PostgreSQL восстанавливается до миграций и запуска фоновой синхронизации. В дампе есть аккаунты с прежними паролями, личные списки, оценки, закладки, прогресс, настройки и уведомления. JacRed получит сохранённые раздачи и настройки индексаторов. Кэш видеоданных TorrServer наполнится при просмотре. [Формат дампа PostgreSQL](https://www.postgresql.org/docs/16/app-pgdump.html)

## Проверка после запуска

На компьютере, с которого подключаешься к серверу, открой SSH-туннель и держи его запущенным. Замени `user@host` на адрес сервера и свой логин.

```bash
ssh -N -L 8001:127.0.0.1:8000 user@host
```

Открой [afime](http://127.0.0.1:8001/), войди существующим аккаунтом и проверь списки, оценки, позицию в серии и поиск RuTracker. Если для приложения указан другой порт, замени `8000` в команде туннеля.

Для доступа по домашней сети задай в `.env` адрес Ubuntu в `APP_BIND`, добавь его в `DJANGO_ALLOWED_HOSTS` и выполни `docker compose -p afime up -d --no-deps web`. После этого проверь плеер с телефона через домашний Wi-Fi.

## HTTPS через Nginx

Если Nginx принимает HTTPS на том же сервере и передаёт запросы в afime по HTTP, добавь домен в `DJANGO_ALLOWED_HOSTS` и включи распознавание HTTPS за прокси. Сохрани остальные адреса из своего списка.

```dotenv
APP_BIND=127.0.0.1
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,afime.example.com
DJANGO_TRUST_PROXY_HTTPS=1
DJANGO_SECURE_COOKIES=1
```

Для WebSocket добавь в блок `http` Nginx (вне `server`) правило переключения соединения.

```nginx
map $http_upgrade $afime_connection {
    default upgrade;
    '' close;
}
```

В Nginx в существующем `location`, который направляет запросы в afime, передай исходный домен и перезапиши заголовок протокола значением, определённым самим Nginx.

```nginx
proxy_http_version 1.1;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection $afime_connection;
proxy_set_header Host $http_host;
proxy_set_header X-Forwarded-Proto $scheme;
```

В Docker один процесс Uvicorn доставляет изменения комнаты через WebSocket. HTTP-запросы и видео остаются на потоках WSGI. При блокировке WebSocket клиент продолжает опрашивать сервер по HTTP. Не увеличивай число процессов без общего канала событий между ними.

Включай `DJANGO_TRUST_PROXY_HTTPS`, только если веб-порт afime доступен прокси по loopback или закрытой сети, а прокси перезаписывает заголовок клиента. `DJANGO_SECURE_COOKIES=1` подходит для доступа через HTTPS. [Настройка HTTPS-прокси в Django](https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header) · [Заголовки прокси в Nginx](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header)

После изменения конфига Nginx выполни `sudo nginx -t && sudo systemctl reload nginx`. Чтобы применить изменения `.env`, запусти обновление или пересоздай сервис `web` с текущим Compose-файлом. Затем открой страницу входа заново по HTTPS и войди в аккаунт. Ошибка `400` с `Invalid HTTP_HOST header` указывает на `DJANGO_ALLOWED_HOSTS`. При `403 CSRF` с `Origin checking failed` проверь оба заголовка и `DJANGO_TRUST_PROXY_HTTPS`.

При прямом воспроизведении afime отправляет `X-Accel-Buffering: no`, чтобы Nginx сразу передавал части видео браузеру. Если конфиг задаёт `proxy_ignore_headers`, проверь, что для afime он не игнорирует `X-Accel-Buffering`. После обновления проверь два одновременных просмотра и перемотку на используемой раздаче. [Буферизация ответов в Nginx](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering)

## Обновление через GitHub Releases

На Ubuntu один раз установи GitHub CLI и войди в аккаунт, у которого есть доступ к приватному репозиторию. Команда входа покажет код для подтверждения в браузере. [Установка GitHub CLI](https://cli.github.com/manual/installation)

```bash
gh auth login --hostname github.com --web
```

Если afime установлен из архива, скачай скрипт обновления в папку действующей установки один раз.

```bash
cd ~/afime
gh api 'repos/aleksander431/afime./contents/scripts/update-ubuntu.sh' \
  -H 'Accept: application/vnd.github.raw+json' > scripts/update-ubuntu.sh.tmp \
  && mv scripts/update-ubuntu.sh.tmp scripts/update-ubuntu.sh
```

Чтобы установить последний опубликованный релиз, запускай из той же папки:

```bash
bash scripts/update-ubuntu.sh
```

Если Docker на сервере запускается через `sudo`, запускай скрипт под тем же пользователем, под которым выполнил `gh auth login`. Переменная `AFIME_DOCKER_SUDO` добавляет `sudo` к командам Docker.

```bash
AFIME_DOCKER_SUDO=1 bash scripts/update-ubuntu.sh
```

Скрипт скачивает исходники в `releases/`, применяет миграции и ждёт запуска сервисов. Он использует действующий `.env` и имя проекта Compose, поэтому аккаунты, прогресс и индекс JacRed сохраняются. Если при первой установке ты выбрал другое имя проекта, задай его в `AFIME_COMPOSE_PROJECT`. Чтобы установить конкретный релиз, передай его тег, например `bash scripts/update-ubuntu.sh v0.1.0`. [Загрузка исходников релиза](https://cli.github.com/manual/gh_release_download)

## Google Cast

Для трансляции с Chrome на Android или компьютере открой afime по HTTPS. Телевизор и отправитель должны видеть друг друга в локальной сети. С самого телевизора должен быть доступен тот же домен с доверенным сертификатом. На странице плеера для авторизованных участников загружается [Web Sender SDK Google](https://developers.google.com/cast/docs/web_sender/integrate) с www.gstatic.com.

После обновления примени миграции, включая `0020_cast_stream`. Прокси должен передавать исходный Host, X-Forwarded-Proto, Range и If-Range, сохранять ответы 206 и заголовки CORS. Телевизор самостоятельно запрашивает видео без cookie браузера. Если перед приложением есть дополнительная авторизация, проверь доступ приёмника к GET, HEAD и OPTIONS на `/player/cast/<uuid>/<asset>`. Создание и отзыв ссылки остаются за авторизацией afime и CSRF. Не открывай TorrServer наружу.

Ссылка даёт доступ к одному видео на шесть часов. Не публикуй её и исключи URL с идентификаторами трансляций из журналов прокси. Кнопка «Вернуть в плеер» останавливает трансляцию и отзывает ссылку. Истёкшие записи удаляются при следующем запуске трансляции. Для сохранения прогресса, смены серий и синхронизации комнаты оставь вкладку открытой. При приостановке фоновой вкладки эти функции могут задерживаться.

При возврате в тот же плеер afime пытается подключиться к текущей сессии Google Cast без перезапуска видео. Браузер должен видеть активный приёмник. Проверяются владелец, раздача, файл, режим просмотра и срок действия ссылки. Пока вкладка закрыта, браузер не отправляет прогресс на сервер.

Для проверки запусти MP4, нажми значок трансляции и выбери телевизор. Проверь паузу, перемотку, следующую серию и возврат в браузер. Повтори с MKV, выбрав озвучку до начала трансляции. Поток HLS передаётся без дополнительного перекодирования, поэтому [поддержка кодеков зависит от устройства](https://developers.google.com/cast/docs/media). В комнате проверь паузу и перемотку со второго устройства через afime. Гости запускать трансляцию не могут.

## Качество видео и VAAPI

Варианты качества определяются через ffprobe по фактической высоте видеопотока. Например, для видео 3840×1600 максимальный вариант перекодирования — 1440p. Оригинал доступен независимо от результата проверки. Целевые битрейты видео для 360p, 480p, 720p, 1080p, 1440p и 2160p составляют 1, 2, 4, 8, 14 и 25 Мбит/с соответственно. Звук AAC добавляет до 160 Кбит/с. При плохом соединении самого сервера с пирами выбирай раздачу с меньшим битрейтом. Перекодирование снижает трафик от сервера до зрителя.

При установке и обновлении новые скрипты подключают к web-контейнеру только устройство /dev/dri/renderD128 и его группу. Для запуска без видеокарты задай AFIME_VAAPI=off перед командой установки или обновления. Если используется скрипт обновления от v0.4.1 или более ранней версии, после загрузки нового релиза сохрани новую версию скрипта и повтори обновление из корня установки. Если у тебя есть локальные правки скрипта, предварительно сохрани их. Замени ТЕГ на фактический тег скачанного релиза.

```bash
tag=ТЕГ
install -m 700 "releases/$tag/scripts/update-ubuntu.sh" scripts/update-ubuntu.sh
bash scripts/update-ubuntu.sh "$tag"
```

Для запуска из Git с Docker Compose используй следующие параметры также при последующих запусках.

```bash
export AFIME_RENDER_GID=$(stat -c %g /dev/dri/renderD128)
docker compose -p afime -f compose.yaml -f compose.vaapi.yaml up -d --build
```

В админке открой мониторинг сервера. При доступном аппаратном кодировщике H.264 появится VAAPI. Проверь поток с изменённым качеством и перемотку. В списке отображаются потоки последних 45 секунд, средний битрейт исходного файла и фактический битрейт последнего фрагмента. Скорость выше 1× означает, что фрагмент подготовлен быстрее своей длительности. Загрузка GPU отображается, если драйвер предоставляет gpu_busy_percent. При ошибке VAAPI сервер повторяет кодирование на CPU. Проверяй производительность 4K на своих файлах. Цветокоррекция HDR в SDR не выполняется.

По умолчанию одновременно кодируются два фрагмента. Параметр AFIME_TRANSCODE_LIMIT в .env допускает значения от 1 до 8 на процесс web. Каждый клиент запрашивает свои фрагменты по шесть секунд. Они передаются из памяти, файлы на диске не создаются. При закрытии вкладки уже запущенный фрагмент может завершиться. Для проверки Cast выбери качество до подключения телевизора и убедись, что он открывает HTTPS-адрес сервера. В комнате проверь разные настройки качества в двух браузерах.
