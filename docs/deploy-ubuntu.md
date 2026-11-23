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
