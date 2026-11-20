# Anime Tracker

Домашний веб-трекер аниме. Это стартовый репозиторий для разработки в Codex. В основе есть Django, PostgreSQL, контейнеры Prowlarr и TorrServer, стартовая страница и проверка БД. Каталог, аккаунты с приглашениями, личные данные, поиск раздач и плеер запланированы в [ТЗ 0.6](docs/spec.md). [Этапы разработки и первая задача для Codex](docs/roadmap.md).

## Запуск в Docker

Понадобится Docker с Compose v2. Работай из папки с `compose.yaml`.

```bash
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48)); print(secrets.token_urlsafe(32))"
```

Запиши первую сгенерированную строку как `DJANGO_SECRET_KEY`, вторую как `POSTGRES_PASSWORD` в `.env`.

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

Открой [стартовую страницу](http://127.0.0.1:8000/) и [проверку БД](http://127.0.0.1:8000/healthz/). Django применяет миграции через одноразовый сервис `migrate` перед запуском веб-сервиса. БД и настройки медиасервисов сохраняются в отдельных томах.

Prowlarr для первичной настройки доступен на [127.0.0.1:9696](http://127.0.0.1:9696/). Если Docker работает на другом компьютере, локальный доступ к интерфейсу можно получить через SSH-туннель `ssh -L 9696:127.0.0.1:9696 USER@SERVER`. В Prowlarr добавляются доступные владельцу индексаторы. TorrServer доступен по имени `torrserver` внутри Compose.

Для проверки с телефона можно задать `APP_BIND` равным адресу сервера в домашней сети и добавить этот адрес к `DJANGO_ALLOWED_HOSTS`. Интерфейсы БД и TorrServer доступны только контейнерам, а Prowlarr привязан к loopback сервера.

## Проверки без Docker

Локальные проверки используют SQLite. На Linux и macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export DJANGO_SECRET_KEY=temporary-local-test-only
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test anime_tracker
```

Для проверок на PostgreSQL после запуска Compose:

```bash
docker compose exec web python manage.py test anime_tracker
```

Системные команды миграций и проверки применяются к тестовому окружению. Workflow GitHub Actions находится в `.github/workflows/ci.yml`. Сохраняй `AGENTS.md` и скрытые файлы при загрузке в GitHub.
