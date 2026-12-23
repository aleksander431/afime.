"""On-demand RuTracker search. Never follow forum links or forward cookies to the API."""
import re
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from django.conf import settings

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
FAIL = "Не удалось получить выдачу RuTracker. Проверьте доступ к сайту с сервера."


def search(query):
    headers = {"User-Agent": "afime/0.8"}
    cookie = settings.RUTRACKER_SESSION
    if cookie:
        if not re.fullmatch(r"[!-~]{1,4096}", cookie) or ";" in cookie:
            raise MediaServiceError(LOGIN)
        headers["Cookie"] = "bb_session=" + cookie
    request = Request("https://rutracker.org/forum/tracker.php?" + urlencode({"nm": query}), headers=headers)
    try:
        with media.opener.open(request, timeout=8) as response:
            data = response.read(media.MAX_SEARCH_BYTES + 1)
            charset = response.headers.get_content_charset()
    except HTTPError as exc:
        exc.close()
        raise MediaServiceError(LOGIN if exc.code == 401 or "login.php" in exc.headers.get("Location", "") else FAIL) from exc
    except (OSError, HTTPException) as exc:
        raise MediaServiceError(FAIL) from exc
    if len(data) > media.MAX_SEARCH_BYTES:
        raise MediaServiceError(FAIL)
    html = data.decode("utf-8" if charset == "utf-8" else "cp1251", "replace")
    parser = Titles()
    parser.feed(html)
    if not parser.rows:
        if "login_password" in html:
            raise MediaServiceError(LOGIN)
        if "ничего не найдено" not in html.lower() and "не найдено подходящих" not in html.lower():
            raise MediaServiceError(FAIL)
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
