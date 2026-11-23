from django.conf import settings
from django.db import transaction

from . import shikimori
from .models import Anime, SequelSubscription
from .release_sync import SyncJob, refresh_job
from .sequel_delivery import publish_relations


JOB = "sequels"


def publish_batch(rows, ids, observed_at):
    requested = set(ids)
    complete = set()
    for row in rows:
        identifier = shikimori.positive_id(row.get("id"))
        if identifier not in requested:
            continue
        with transaction.atomic():
            anime = Anime.objects.select_for_update(no_key=True).filter(pk=identifier).first()
            if anime and publish_relations(anime, row.get("related"), observed_at):
                complete.add(identifier)
    return len(complete)


def refresh(now, *, animes=None, batches=4):
    if animes is None:
        subscribed_ids = SequelSubscription.objects.filter(user__is_active=True).values("anime_id")
        animes = Anime.objects.filter(pk__in=subscribed_ids)
    job = SyncJob(JOB, shikimori.SEQUELS_QUERY, "sequels_synced_at", "sequels_attempted_at", publish_batch)
    return refresh_job(job, animes, now, settings.SEQUEL_SYNC_INTERVAL_SECONDS, batches=batches)
