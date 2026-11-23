from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Callable

from django.conf import settings
from django.db import connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from . import catalog, shikimori
from .models import Anime, ListEntry, SyncState
from .notice_delivery import FOLLOWED_STATUSES, record_episodes


JOB = "episode-schedule"
ACTIVE = (Anime.Status.ANONS, Anime.Status.ONGOING)
LOCK_ID = 0x4166696D65536368
local_lock = Lock()
BUSY = "Расписание обновляется. Сейчас показаны сохранённые данные."
BACKLOG = "Показано сохранённое расписание. Обновление списка продолжается."


@dataclass(frozen=True)
class SyncResult:
    checked: int = 0
    problem: str = ""
    remaining: bool = False
    retry_at: datetime | None = None


@dataclass(frozen=True)
class SyncJob:
    name: str
    query: str
    complete_field: str
    attempt_field: str
    publish: Callable


@contextmanager
def exclusive():
    if connection.vendor != "postgresql":
        acquired = local_lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                local_lock.release()
        return

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_ID])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK_ID])


def followed_animes():
    entries = ListEntry.objects.filter(status__in=FOLLOWED_STATUSES, user__is_active=True)
    return Anime.objects.filter(pk__in=entries.values("anime_id")).filter(
        Q(status__in=(*ACTIVE, "")) | Q(status=Anime.Status.RELEASED, schedule_synced_at__isnull=True),
    )


def publish_batch(rows, ids, observed_at):
    requested = set(ids)
    complete = set()
    for row in rows:
        identifier = shikimori.positive_id(row.get("id"))
        if identifier not in requested:
            continue
        fields = catalog.metadata_at({key: row[key] for key in shikimori.SCHEDULE_KEYS if key in row}, observed_at)
        with transaction.atomic():
            anime = Anime.objects.select_for_update(no_key=True).filter(pk=identifier).first()
            if anime and (anime.schedule_synced_at is None or anime.schedule_synced_at <= observed_at):
                for key, value in fields.items():
                    setattr(anime, key, value)
                if fields:
                    anime.save(update_fields=fields)
                record_episodes(anime, fields, observed_at)
        if fields.get("schedule_synced_at") is not None:
            complete.add(identifier)
    return len(complete)


def backoff(state, problem, interval_seconds, retry_seconds=0):
    state.failures += 1
    delay = min(60 * 2 ** min(state.failures - 1, 6), interval_seconds)
    state.next_attempt_at = timezone.now() + timedelta(seconds=max(delay, retry_seconds))
    state.problem = problem
    state.save(update_fields=["failures", "next_attempt_at", "problem"])
    return state.next_attempt_at


def refresh(animes, now, *, batches=1):
    job = SyncJob(JOB, shikimori.SCHEDULE_QUERY, "schedule_synced_at", "schedule_attempted_at", publish_batch)
    return refresh_job(job, animes, now, settings.RELEASE_SYNC_INTERVAL_SECONDS, batches=batches)


def refresh_job(job, animes, now, interval_seconds, *, batches):
    interval = timedelta(seconds=interval_seconds)
    due = animes.filter(
        Q(**{f"{job.complete_field}__isnull": True}) | Q(**{f"{job.complete_field}__lte": now - interval}),
    ).order_by(F(job.attempt_field).asc(nulls_first=True), F(job.complete_field).asc(nulls_first=True), "pk")
    if not due.exists():
        return SyncResult()
    with exclusive() as acquired:
        if not acquired:
            return SyncResult(problem=BUSY, remaining=True)
        state, _ = SyncState.objects.get_or_create(name=job.name)
        if state.next_attempt_at and state.next_attempt_at > timezone.now():
            return SyncResult(problem=state.problem, retry_at=state.next_attempt_at)
        attempted = set()
        checked = 0
        partial = False
        for _ in range(batches):
            ids = list(due.exclude(pk__in=attempted).values_list("pk", flat=True)[:settings.RELEASE_SYNC_BATCH_SIZE])
            if not ids:
                break
            attempted.update(ids)
            observed_at = timezone.now()
            try:
                data, errors = shikimori.query(job.query, {
                    "ids": ",".join(map(str, ids)), "limit": len(ids),
                })
                rows = shikimori.anime_rows(data, errors)
            except shikimori.ShikimoriError as error:
                retry_at = backoff(state, catalog.OUTAGE, interval_seconds, error.retry_seconds or 0)
                return SyncResult(checked, catalog.OUTAGE, retry_at=retry_at)
            Anime.objects.filter(pk__in=ids).update(**{job.attempt_field: observed_at})
            published = job.publish(rows, ids, observed_at)
            checked += published
            partial |= bool(errors) or published != len(ids)
        if partial:
            retry_at = backoff(state, catalog.PARTIAL, interval_seconds)
            return SyncResult(checked, catalog.PARTIAL, retry_at=retry_at)
        if checked:
            state.last_success_at = timezone.now()
            state.next_attempt_at = None
            state.failures = 0
            state.problem = ""
            state.save(update_fields=["last_success_at", "next_attempt_at", "failures", "problem"])
        remaining = due.exclude(pk__in=attempted).exists()
        return SyncResult(checked, BACKLOG if remaining else "", remaining)
