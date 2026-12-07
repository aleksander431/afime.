import json
import logging
import os
from http.client import HTTPException
from signal import SIGINT, SIGTERM, signal
from threading import Event, Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


JACRED = "http://jacred:9117"
ANIME_FORUMS = (33, 1105, 2491, 1389, 1106, 1391)
TOPICS_PER_FORUM = 50
ANIME_FORUM_QUERY = urlencode({"cat": ",".join(map(str, ANIME_FORUMS))})
logger = logging.getLogger(__name__)


def request(path, *, timeout):
    try:
        with urlopen(JACRED + path, timeout=timeout) as response:
            return response.read(64 * 1024).decode("utf-8", errors="replace").strip()
    except HTTPError as error:
        error.close()
        raise


def error_label(error):
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, URLError) and isinstance(error.reason, OSError):
        error = error.reason
    label = type(error).__name__
    if isinstance(error, OSError) and error.strerror:
        return f"{label}: {error.strerror}"
    return label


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
        if result == "work":
            logger.info("JacRed уже обновляет RuTracker. Ждём следующего запуска")
            break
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


def archive_jobs():
    data = json.loads(request("/health/background-jobs", timeout=10))
    return {job["job"] for job in data["jobs"] if job["tracker"].casefold() == "rutracker"}


def queue_archive_refresh(stopping):
    jobs = archive_jobs()
    if "ParseAllTask" in jobs:
        return False
    if "UpdateTasksParse" not in jobs:
        result = request(f"/cron/rutracker/UpdateTasksParse?{ANIME_FORUM_QUERY}", timeout=30)
        if result != "ok":
            logger.warning("JacRed отложил обновление карты разделов RuTracker")
            return False

    while not stopping.is_set():
        if "UpdateTasksParse" not in archive_jobs():
            break
        stopping.wait(10)
    if stopping.is_set():
        return False

    result = request(f"/cron/rutracker/ParseAllTask?{ANIME_FORUM_QUERY}", timeout=30)
    if result != "ok":
        logger.warning("JacRed отложил полный обход разделов RuTracker")
        return False
    logger.info("JacRed запустил полный обход шести аниме-разделов RuTracker")
    return True


def archive_schedule(stopping, interval):
    while not stopping.is_set():
        try:
            queued = queue_archive_refresh(stopping)
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            logger.warning("Ошибка запуска полного обхода RuTracker (%s)", error_label(error))
            queued = False
        stopping.wait(interval if queued else min(interval, 300))


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    interval = int(os.environ.get("RUTRACKER_REFRESH_INTERVAL_SECONDS", "3600"))
    if interval <= 0:
        raise SystemExit("RUTRACKER_REFRESH_INTERVAL_SECONDS должен быть положительным числом")
    archive_interval = int(os.environ.get("RUTRACKER_ARCHIVE_REFRESH_INTERVAL_SECONDS", "86400"))
    if archive_interval <= 0:
        raise SystemExit("RUTRACKER_ARCHIVE_REFRESH_INTERVAL_SECONDS должен быть положительным числом")
    stopping = Event()
    for signum in (SIGINT, SIGTERM):
        signal(signum, lambda *_: stopping.set())
    Thread(target=archive_schedule, args=(stopping, archive_interval), daemon=True).start()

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
