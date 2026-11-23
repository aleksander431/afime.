import json
import re
from http.client import HTTPException
from threading import BoundedSemaphore
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from django.conf import settings
from django.core.cache import cache

from .dubs import description_studios


TOPIC_HOSTS = {"rutracker.org", "www.rutracker.org", "rutracker.net", "www.rutracker.net"}
TOPIC_NUMBER = re.compile(r"[1-9][0-9]{0,11}")
MAX_DETAILS_BYTES = 2 * 1024 * 1024
MAX_TOPICS_PER_REQUEST = 2
network_slots = BoundedSemaphore(MAX_TOPICS_PER_REQUEST)


def topic_id(url):
    if not isinstance(url, str) or len(url) > 400:
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.hostname not in TOPIC_HOSTS or parts.username is not None
                or parts.port not in (None, 443) or parts.path != "/forum/viewtopic.php"):
            return None
        values = parse_qs(parts.query).get("t", ())
    except ValueError:
        return None
    return values[0] if len(values) == 1 and TOPIC_NUMBER.fullmatch(values[0]) else None


def topic_url(identifier):
    return f"https://rutracker.org/forum/viewtopic.php?t={identifier}"


def cached_dubs(identifier):
    return cache.get(f"rutracker:dubs:{identifier}") if identifier else None


def fetch_direct(identifier, opener):
    request = Request(topic_url(identifier), headers={"Accept": "text/html", "User-Agent": "afime/0.1"})
    with opener.open(request, timeout=4) as response:
        data = response.read(MAX_DETAILS_BYTES + 1)
        if len(data) > MAX_DETAILS_BYTES:
            return None
        charset = response.headers.get_content_charset() or "windows-1251"
    return description_studios(data.decode(charset, errors="replace"), topic=True)


def fetch_via_proxy(identifier, opener):
    url = settings.RUTRACKER_DETAILS_PROXY_URL
    if not url:
        return None
    body = json.dumps({"cmd": "request.get", "url": topic_url(identifier), "maxTimeout": 30000}).encode()
    request = Request(url, data=body, headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=32) as response:
        data = response.read(MAX_DETAILS_BYTES + 1)
    if len(data) > MAX_DETAILS_BYTES:
        return None
    result = json.loads(data)
    solution = result.get("solution") if isinstance(result, dict) and result.get("status") == "ok" else None
    if not isinstance(solution, dict) or solution.get("status") != 200 or topic_id(solution.get("url")) != identifier:
        return None
    return description_studios(solution.get("response"), topic=True)


def fetch_dubs(identifier, opener):
    if not isinstance(identifier, str) or not TOPIC_NUMBER.fullmatch(identifier):
        return None
    if (stored := cached_dubs(identifier)) is not None:
        return stored
    lock = f"rutracker:dubs-in-progress:{identifier}"
    if not cache.add(lock, True, timeout=45):
        return None
    acquired = network_slots.acquire(timeout=3)
    try:
        if not acquired:
            return None
        for fetch in (fetch_direct, fetch_via_proxy):
            try:
                studios = fetch(identifier, opener)
            except HTTPError as error:
                error.close()
                continue
            except (HTTPException, OSError, ValueError, LookupError):
                continue
            if studios is not None:
                cache.set(f"rutracker:dubs:{identifier}", studios, timeout=3600 * 24)
                return studios
        cache.set(f"rutracker:dubs:{identifier}", False, timeout=120)
        return False
    finally:
        if acquired:
            network_slots.release()
        cache.delete(lock)
