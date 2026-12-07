import logging
import os
from http.client import HTTPException
from signal import SIGINT, SIGTERM, signal
from threading import Event
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen


JACRED = "http://jacred:9117"
ANIME_FORUMS = (33, 1105, 2491, 1389, 1106, 1391)
TOPICS_PER_FORUM = 50
logger = logging.getLogger(__name__)


def request(path, *, timeout):
    try:
        with urlopen(JACRED + path, timeout=timeout) as response:
            return response.read(4096).decode("utf-8", errors="replace").strip()
    except HTTPError as error:
        error.close()
        raise


def error_label(error):
    return f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__


def refresh(stopping):
    refreshed = 0
    for forum in ANIME_FORUMS:
        if stopping.is_set():
            return False
        query = urlencode({"page": 0, "cat": forum, "maxTopics": TOPICS_PER_FORUM})
        try:
            result = request(f"/cron/rutracker/parse?{query}", timeout=300)
        except (OSError, HTTPException) as error:
            logger.warning("Ошибка обновления раздела %s (%s)", forum, error_label(error))
            continue
        if result == f"{forum} - 0 - True":
            refreshed += 1
            logger.info("Раздел %s проверен", forum)
        else:
            logger.warning("JacRed не подтвердил обновление раздела %s", forum)

    if not refreshed or stopping.is_set():
        return False
    try:
        if request("/jsondb/save", timeout=30) != "ok":
            logger.warning("JacRed не подтвердил сохранение индекса")
            return False
    except (OSError, HTTPException) as error:
        logger.warning("Ошибка сохранения индекса (%s)", error_label(error))
        return False
    logger.info("Индекс сохранён. Проверено разделов %s из %s", refreshed, len(ANIME_FORUMS))
    return refreshed == len(ANIME_FORUMS)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    interval = int(os.environ.get("RUTRACKER_REFRESH_INTERVAL_SECONDS", "3600"))
    if interval <= 0:
        raise SystemExit("RUTRACKER_REFRESH_INTERVAL_SECONDS должен быть положительным числом")
    stopping = Event()
    for signum in (SIGINT, SIGTERM):
        signal(signum, lambda *_: stopping.set())

    while not stopping.is_set():
        started = monotonic()
        logger.info("Начато обновление RuTracker")
        if refresh(stopping):
            delay = max(0, interval - (monotonic() - started))
        else:
            delay = min(interval, 300)
        if not stopping.is_set():
            logger.info("До следующего запуска %s сек.", round(delay))
            stopping.wait(delay)


if __name__ == "__main__":
    main()
