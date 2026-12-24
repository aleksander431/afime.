"""Read scheduling reports and pause future jobs without Docker socket access."""
import json
import re
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.utils.timezone import now


PHASES = {
    "checking": "Идёт проверка разделов",
    "failed": "JacRed не подтвердил обновление",
    "interrupted": "Предыдущая проверка прервана",
    "busy": "JacRed занят обходом архива",
    "paused": "Пауза",
    "ok": "Проверены 6 разделов, индекс сохранён",
}


def stamp(value):
    if type(value) is int and 0 < value < 4102444800:
        return datetime.fromtimestamp(value, timezone.utc)


def snapshot():
    directory = settings.REFRESH_REPORTS
    try:
        scheduled = set((directory / "schedule").read_text().split())
    except OSError:
        scheduled = set()
    try:
        report = json.loads((directory / "rutracker.json").read_text())
    except (OSError, ValueError):
        report = {}
    if report and not settings.LITE:
        scheduled.add("rutracker")
    return {key for key in scheduled if re.fullmatch("[a-z0-9_-]{1,64}", key)}, report


def dashboard(rows):
    record = next((row for row in rows if row.service == "jacred"), None)
    if record is None:
        return
    scheduled, report = snapshot()
    counts = record.tracker_counts
    entries = []
    for key in sorted(scheduled | counts.keys()):
        enabled = key in scheduled
        entry = {"name": key, "count": counts.get(key), "scheduled": enabled,
                 "paused": enabled and (settings.REFRESH_CONTROL / (key + ".paused")).exists()}
        if enabled and key == "rutracker":
            success = stamp(report.get("success"))
            entry["events"] = [(stamp(e["at"]), PHASES[e["phase"]]) for e in report.get("events", [])
                               if isinstance(e, dict) and e.get("phase") in PHASES and stamp(e.get("at"))]
            entry.update(cooldown=report.get("phase") == "failed", completed=success, phase=PHASES.get(report.get("phase")),
                         failures=report.get("failures", 0), retry=stamp(report.get("next")),
                         stale=bool(success and success < now() - timedelta(hours=24)))
        elif enabled:
            try:
                entry["completed"] = stamp(int((settings.REFRESH_REPORTS / (key + ".completed")).stat().st_mtime))
            except OSError:
                pass
        entries.append(entry)
    return entries
