import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY before running Django.")

DEBUG = False
AFIME_MODE = os.environ.get("AFIME_MODE", "full")
if AFIME_MODE not in ("full", "lite"):
    raise ImproperlyConfigured("AFIME_MODE must be full or lite")
LITE = AFIME_MODE == "lite"
REFRESH_CONTROL = Path("/control")
REFRESH_REPORTS = Path("/reports")
RUTRACKER_SOLVER = os.environ.get("AFIME_FLARESOLVERR") == "1"
RUTRACKER_SESSION_FILE = Path.home() / ".afime" / "bb_session"
RUTRACKER_SESSION = os.environ.get("RUTRACKER_SESSION", "")
LITE_SEARCH = os.environ.get("AFIME_LITE_SEARCH") == "1"
JACRED_URL = os.environ.get("JACRED_URL", "http://jacred:9117").rstrip("/")
JACRED_API_KEY = os.environ.get("JACRED_API_KEY", "")
KNABEN_SEARCH_URL = os.environ.get("KNABEN_SEARCH_URL", "https://api.knaben.org/v2/search")
SHIKIMORI_URL = os.environ.get("SHIKIMORI_URL", "https://shikimori.io").rstrip("/")
SHIKIMORI_GRAPHQL_URL = os.environ.get("SHIKIMORI_GRAPHQL_URL", "https://shikimori.io/api/graphql").strip()
TORRSERVER_URL = os.environ.get("TORRSERVER_URL", "http://torrserver:8090").rstrip("/")
RUTRACKER_DETAILS_PROXY_URL = os.environ.get("RUTRACKER_DETAILS_PROXY_URL", "").strip()


def bounded_int(name, default, minimum, maximum):
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as error:
        raise ImproperlyConfigured(f"{name} must be an integer.") from error
    if not minimum <= value <= maximum:
        raise ImproperlyConfigured(f"{name} must be between {minimum} and {maximum}.")
    return value


SEGMENT_CACHE_MB = bounded_int("AFIME_SEGMENT_CACHE_MB", 16 if LITE else 64, 0, 512)
TRANSCODE_LIMIT = bounded_int("AFIME_TRANSCODE_LIMIT", 1 if LITE else 2, 1, 8)
RELEASE_SYNC_INTERVAL_SECONDS = bounded_int("RELEASE_SYNC_INTERVAL_SECONDS", 1800, 60, 86400)
RELEASE_SYNC_BATCH_SIZE = bounded_int("RELEASE_SYNC_BATCH_SIZE", 50, 1, 50)
SEQUEL_SYNC_INTERVAL_SECONDS = bounded_int("SEQUEL_SYNC_INTERVAL_SECONDS", 21600, 60, 86400)
configured_hosts = os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",")
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
ALLOWED_HOSTS.extend(host.strip() for host in configured_hosts if host.strip())

ROOT_URLCONF = "anime_tracker.urls"
WSGI_APPLICATION = "anime_tracker.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home" if LITE else "account"
LOGOUT_REDIRECT_URL = "home"
SESSION_COOKIE_SECURE = os.environ.get("DJANGO_SECURE_COOKIES") == "1"
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
if os.environ.get("DJANGO_TRUST_PROXY_HTTPS") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

STATIC_URL = "/static/"
STATIC_ROOT = Path(__file__).resolve().parent.parent / "staticfiles"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{validator}"}
    for validator in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [os.path.join(os.path.dirname(__file__), "templates")],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "anime_tracker.notifications.navigation",
    ]},
}]

INSTALLED_APPS = [
    "anime_tracker.apps.TrackerAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "anime_tracker.apps.AnimeTrackerConfig",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "anime_tracker.accounts.SessionAccessMiddleware",
    "anime_tracker.accounts.LoginThrottleMiddleware",
    "anime_tracker.lite.ModeMiddleware",
]

if postgres_host := os.environ.get("POSTGRES_HOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "HOST": postgres_host,
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.environ["POSTGRES_USER"],
            "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        }
    }
else:
    DATABASES = {
        "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": "db.sqlite3"}
    }

LANGUAGE_CODE = "ru"
TIME_ZONE = "UTC"
USE_TZ = True
