"""On-demand RuTracker search. Never follow forum links or forward cookies to the API."""
import json
import re
from hashlib import sha256
from threading import Lock
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request

from django.conf import settings
from django.core.cache import cache
from django.views.decorators.debug import sensitive_variables

from . import tracker_session

from . import media_services as media
from .media_services import MediaServiceError


class Titles(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.seeds = {}
        self.sizes = {}
        self.row_topic = None
        self.topic = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.row_topic = None
            self.column = 0
        if tag == "td" and self.row_topic and "data-ts_text" in attrs:
            number = attrs["data-ts_text"] or ""
            classes = (attrs.get("class") or "").split()
            if "seedmed" in classes:
                self.column = 1
            if re.fullmatch(r"[0-9]{1,16}", number):
                if self.column == 0 and int(number):
                    self.sizes[self.row_topic] = int(number)
                elif self.column == 1:
                    self.seeds[self.row_topic] = int(number)
            self.column += 1
        if tag == "a":
            topic = attrs.get("data-topic_id") or ""
            if re.fullmatch(r"[1-9][0-9]{0,9}", topic):
                self.topic = topic
                self.row_topic = topic
                self.column = 0
                self.parts = []

    def handle_data(self, data):
        if self.topic:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.topic:
            title = " ".join("".join(self.parts).split())[:512]
            if title and len(self.rows) < 50:
                self.rows[self.topic] = title
            self.topic = None


LOGIN = "RuTracker требует входа. Попросите администратора обновить сессию RuTracker."
FAIL = "Не удалось подключиться к RuTracker. Проверьте доступ к сайту с сервера."
CHALLENGE = "RuTracker запросил проверку браузера (Cloudflare). Откройте поиск в браузере и вставьте magnet-ссылку выбранной раздачи."


def challenge(data):
    sample = data[:65536].lower()
    return any(marker in sample for marker in (b"cf-chl-", b"/cdn-cgi/challenge-platform/", b"<title>just a moment...</title>"))


def http_problem(exc):
    if exc.code == 401 or "login.php" in exc.headers.get("Location", ""):
        return LOGIN
    if exc.code == 429:
        return "RuTracker ограничил частоту запросов (HTTP 429). Повторите поиск позже."
    if exc.headers.get("cf-mitigated") == "challenge":
        return CHALLENGE
    try:
        if challenge(exc.read(65536)):
            return CHALLENGE
    except (OSError, HTTPException):
        pass
    if exc.code == 403:
        return "RuTracker отклонил запрос сервера (HTTP 403)."
    return f"RuTracker вернул HTTP {exc.code}. Повторите поиск позже."


def search_url(query):
    return "https://rutracker.org/forum/tracker.php?" + urlencode({"nm": query})


class BrowserCheck(MediaServiceError):
    pass


search_slot = Lock()
SOLVER_URL = "http://flaresolverr:8191/v1"
SOLVER_FAIL = "FlareSolverr не получил выдачу. Проверьте контейнер или откройте поиск в браузере."


@sensitive_variables()
def browser_page(query, cookie):
    # Omit session so the browser is destroyed after this one request.
    payload = {"cmd": "request.get", "url": search_url(query), "maxTimeout": 30000}
    if cookie:
        payload["cookies"] = [{"name": "bb_session", "value": cookie,
                               "domain": "rutracker.org", "path": "/", "secure": True}]
    request = Request(SOLVER_URL, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with media.opener.open(request, timeout=35) as response:
            body = response.read(media.MAX_SEARCH_BYTES * 2 + 1)
        if len(body) > media.MAX_SEARCH_BYTES * 2:
            raise MediaServiceError("Ответ FlareSolverr превышает 8 МиБ.")
        result = json.loads(body)
    except HTTPError as exc:
        with exc:
            try:
                detail = exc.read(65536).lower()
            except (HTTPException, OSError):
                detail = b""
        if b"timeout" in detail and b"challenge" in detail:
            raise MediaServiceError("FlareSolverr не прошёл проверку Cloudflare за 30 секунд. Авторизация не проверена.") from None
        raise MediaServiceError(f"FlareSolverr вернул HTTP {exc.code}. Авторизация не проверена.") from None
    except TimeoutError:
        raise MediaServiceError("FlareSolverr не ответил за 35 секунд.") from None
    except (OSError, HTTPException, ValueError):
        raise MediaServiceError(SOLVER_FAIL) from None
    solution = result.get("solution") if isinstance(result, dict) and result.get("status") == "ok" else None
    if not isinstance(solution, dict) or not isinstance(solution.get("url"), str):
        raise MediaServiceError(SOLVER_FAIL)
    try:
        url = urlsplit(solution["url"])
    except ValueError as exc:
        raise MediaServiceError(SOLVER_FAIL) from exc
    if url.scheme != "https" or url.netloc != "rutracker.org":
        raise MediaServiceError(SOLVER_FAIL)
    if url.path == "/forum/login.php":
        raise MediaServiceError(LOGIN)
    html = solution.get("response")
    if (solution.get("status") != 200 or url.path != "/forum/tracker.php"
            or parse_qs(url.query).get("nm") != [query] or not isinstance(html, str)
            or len(html.encode()) > media.MAX_SEARCH_BYTES):
        raise MediaServiceError(SOLVER_FAIL)
    if challenge(html[:65536].encode()):
        raise MediaServiceError(CHALLENGE)
    return html


@sensitive_variables()
def search(query, *, probe=False):
    cookie, source = tracker_session.current()
    if source == "error":
        raise MediaServiceError("Не удалось прочитать файл сессии RuTracker.")
    if cookie and not tracker_session.valid(cookie):
        raise MediaServiceError("Неверный формат сессии RuTracker.")
    key = "ru:search:" + sha256((cookie + "\0" + query).encode()).hexdigest()
    cached = cache.get(key) if settings.RUTRACKER_SOLVER and not probe else None
    if cached is not None:
        return cached
    if not search_slot.acquire(blocking=False):
        raise MediaServiceError("Уже идёт поиск на RuTracker. Повторите через несколько секунд.")
    try:
        try:
            html = direct_page(query, cookie)
        except BrowserCheck:
            if not settings.RUTRACKER_SOLVER:
                raise
            html = browser_page(query, cookie)
        rows = parse_page(html)
        tracker_session.record(cookie, "")
        if settings.RUTRACKER_SOLVER and not probe:
            cache.set(key, rows, timeout=600)
        return rows
    except MediaServiceError as exc:
        tracker_session.record(cookie, str(exc), expired=str(exc) == LOGIN)
        raise
    finally:
        search_slot.release()


@sensitive_variables()
def direct_page(query, cookie):
    headers = {"User-Agent": "afime/0.8"}
    if cookie:
        headers["Cookie"] = "bb_session=" + cookie
    request = Request(search_url(query), headers=headers)
    try:
        with media.opener.open(request, timeout=8) as response:
            data = response.read(media.MAX_SEARCH_BYTES + 1)
            charset = response.headers.get_content_charset()
    except HTTPError as exc:
        with exc:
            problem = http_problem(exc)
            if problem == CHALLENGE:
                raise BrowserCheck(problem) from exc
            raise MediaServiceError(problem) from exc
    except (OSError, HTTPException) as exc:
        raise MediaServiceError(FAIL) from exc
    if challenge(data):
        raise BrowserCheck(CHALLENGE)
    if len(data) > media.MAX_SEARCH_BYTES:
        raise MediaServiceError("Страница RuTracker превышает допустимый размер.")
    return data.decode("utf-8" if charset == "utf-8" else "cp1251", "replace")


def parse_page(html):
    parser = Titles()
    parser.feed(html)
    if not parser.rows:
        if "login_password" in html or "для использования поиска необходимо" in html.lower():
            raise MediaServiceError(LOGIN)
        if "ничего не найдено" not in html.lower() and "не найдено подходящих" not in html.lower():
            raise MediaServiceError("RuTracker ответил, но формат страницы поиска не распознан.")
    return [{"title": title, "indexer": "RuTracker", "direct_topic": topic,
             "size_bytes": parser.sizes.get(topic), "seeders": parser.seeds.get(topic)}
            for topic, title in parser.rows.items()]


def resolve(release):
    topic = release["direct_topic"]
    message = "Не удалось получить magnet-ссылку RuTracker. Выберите другую раздачу."
    request = Request("https://api.t-ru.org/v1/get_tor_topic_data?by=topic_id&val=" + topic)
    data = media.get_json(request, message, timeout=7, max_bytes=262144)
    try:
        info_hash = data["result"][topic]["info_hash"]
    except (KeyError, TypeError) as exc:
        raise MediaServiceError(message) from exc
    if not isinstance(info_hash, str) or not re.fullmatch("[a-fA-F0-9]{40}", info_hash):
        raise MediaServiceError(message)
    return {**release, "link": "magnet:?xt=urn:btih:" + info_hash}
