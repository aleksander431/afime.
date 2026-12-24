import json
import logging
import os
from http.client import HTTPException
from signal import SIGINT, SIGTERM, signal
from pathlib import Path
from threading import Event
from time import time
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


PAUSE = Path("/control/rutracker.paused")
REPORT = Path("/reports/rutracker.json")
PARSE_TIMEOUT = 1500  # JacRed may spend four 300-second waits on one forum.


def paused(stopping):
    return stopping.is_set() or PAUSE.exists()


def refresh(stopping):
    refreshed = 0
    for forum in ANIME_FORUMS:
        if paused(stopping):
            return False
        query = urlencode({"page": 0, "cat": forum, "maxTopics": TOPICS_PER_FORUM})
        try:
            result = request(f"/cron/rutracker/parse?{query}", timeout=PARSE_TIMEOUT)
        except (OSError, HTTPException) as error:
            logger.warning("Ошибка обновления раздела %s (%s)", forum, error_label(error))
            return False
        if result == "work":
            logger.info("JacRed уже обновляет RuTracker. Ждём следующего запуска")
            return False
        if result == f"{forum} - 0 - True":
            refreshed += 1
            logger.info("Раздел %s проверен", forum)
        else:
            logger.warning("JacRed не подтвердил обновление раздела %s", forum)
            return False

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

    deadline = time() + 1860
    while not paused(stopping):
        if time() >= deadline:
            return False
        if "UpdateTasksParse" not in archive_jobs():
            break
        stopping.wait(10)
    if paused(stopping):
        return False

    result = request(f"/cron/rutracker/ParseAllTask?{ANIME_FORUM_QUERY}", timeout=30)
    if result != "ok":
        logger.warning("JacRed отложил полный обход разделов RuTracker")
        return False
    logger.info("JacRed запустил полный обход шести аниме-разделов RuTracker")
    return True


def publish(state, phase, **changes):
    updated = int(time())
    if phase in ("paused", "ok", "failed", "busy") and state.get("phase") != phase:
        state["events"] = ([{"at": updated, "phase": phase}] + state.get("events", []))[:50]
    state.update(changes, phase=phase, updated=updated)
    tmp = REPORT.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf8")
    tmp.replace(REPORT)


def run_cycle(stopping, state, interval, archive_interval):
    if stopping.is_set():
        return
    if PAUSE.exists():
        publish(state, "paused")
        return
    if state.get("next", 0) > time():
        return
    started = int(time())
    due = started + interval
    publish(state, "checking", next=due)
    try:
        if archive_jobs() & {"ParseAllTask", "UpdateTasksParse"}:
            publish(state, "busy", next=int(time()) + 300)
            return
        ok = refresh(stopping)
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        logger.warning("Ошибка проверки JacRed (%s)", error_label(error))
        ok = False
    if stopping.is_set():
        return
    if PAUSE.exists():
        publish(state, "paused")
        return
    now = int(time())
    if not ok:
        failures = state.get("failures", 0) + 1
        if failures >= 3:
            due = max(due, now + 86400)
        delay = max(0, due - now)
        publish(state, "failed", failures=failures, next=due)
        logger.warning("Обновление не подтверждено. Повтор через %s сек.", delay)
        return
    publish(state, "ok", success=now, failures=0, next=due)
    # Do not start expensive archive tasks while the latest listings are unavailable.
    if state.get("archive_due", 0) <= now and not paused(stopping):
        try:
            if queue_archive_refresh(stopping):
                publish(state, "ok", archive_due=int(time()) + archive_interval)
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            logger.warning("Ошибка запуска полного обхода RuTracker (%s)", error_label(error))


def restore_schedule(state, interval):
    phase = state.get("phase")
    if phase in ("failed", "ok", "checking") and state.get("updated"):
        if state.get("interval") != interval:
            delay = max(interval, 86400) if state.get("failures", 0) >= 3 else interval
            state["next"] = state["updated"] + delay
        if phase == "checking":
            phase = "interrupted"
        if state.get("interval") != interval or phase != state["phase"]:
            publish(state, phase, interval=interval)
    state["interval"] = interval


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    interval = int(os.environ.get("RUTRACKER_REFRESH_INTERVAL_SECONDS", "43200"))
    if interval <= 0:
        raise SystemExit("RUTRACKER_REFRESH_INTERVAL_SECONDS должен быть положительным числом")
    archive_interval = int(os.environ.get("RUTRACKER_ARCHIVE_REFRESH_INTERVAL_SECONDS", "86400"))
    if archive_interval <= 0:
        raise SystemExit("RUTRACKER_ARCHIVE_REFRESH_INTERVAL_SECONDS должен быть положительным числом")
    # Older installers wrote the former hourly default into .env.
    if interval == 3600:
        interval = 43200
    stopping = Event()
    for signum in (SIGINT, SIGTERM):
        signal(signum, lambda *_: stopping.set())
    try:
        state = json.loads(REPORT.read_text(encoding="utf8"))
    except (FileNotFoundError, ValueError):
        state = {}
    restore_schedule(state, interval)
    while not stopping.is_set():
        if paused(stopping):
            if state.get("phase") != "paused":
                publish(state, "paused")
        else:
            if state.get("phase") == "paused":
                state["next"] = 0
            run_cycle(stopping, state, interval, archive_interval)
        stopping.wait(15)


if __name__ == "__main__":
    main()
