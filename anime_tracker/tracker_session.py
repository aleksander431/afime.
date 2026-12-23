"""One server-wide RuTracker session, stored outside the application and DB."""
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables


def valid(value):
    return bool(re.fullmatch(r"[!-~]{1,4096}", value)) and ";" not in value and not value.startswith("bb_session=")


@sensitive_variables()
def current():
    try:
        return settings.RUTRACKER_SESSION_FILE.read_text(encoding="ascii"), "admin"
    except FileNotFoundError:
        return settings.RUTRACKER_SESSION, "env" if settings.RUTRACKER_SESSION else ""
    except (OSError, UnicodeError):
        return "", "error"


@sensitive_variables()
def save(value):
    path = settings.RUTRACKER_SESSION_FILE
    if not valid(value):
        raise ValueError
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(value.encode("ascii"))
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    cache.delete(key(value))


def key(value):
    return "ru:status:" + sha256(value.encode()).hexdigest()


def record(value, message, *, expired=False):
    name = key(value)
    cache.set(name, {
        "at": timezone.now(), "message": message,
        "expired": bool(value and (expired or (message and (cache.get(name) or {}).get("expired")))),
    }, timeout=None)


@sensitive_variables()
def status():
    value, source = current()
    return {"source": source, "solver": settings.RUTRACKER_SOLVER,
            "env": bool(settings.RUTRACKER_SESSION), "last": cache.get(key(value))}
