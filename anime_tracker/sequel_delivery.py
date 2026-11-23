from datetime import timedelta

from django.conf import settings
from django.db.models import F, Max

from . import shikimori
from .models import (
    SEQUEL_STAGES, Anime, AnimeRelation, Notification, NotificationPreference, SequelProgress, SequelSubscription,
)


DIRECT_SEQUEL = "sequel"


def direct_relations():
    return AnimeRelation.objects.filter(kind=DIRECT_SEQUEL).exclude(related_id=F("source_id"))


def sequels_enabled(user):
    return NotificationPreference.objects.filter(user=user).values_list("sequels", flat=True).first() is not False


def subscribe(user, anime, now):
    subscription, created = SequelSubscription.objects.get_or_create(user=user, anime=anime)
    fresh = now - timedelta(seconds=settings.SEQUEL_SYNC_INTERVAL_SECONDS)
    if created and anime.sequels_synced_at and anime.sequels_synced_at >= fresh:
        sequels = list(direct_relations().filter(source=anime))
        record_stages([subscription], sequels, True, now)
    return created


def record_stages(subscriptions, relations, complete, observed_at):
    if not subscriptions:
        return
    targets = {relation.related_id: relation for relation in relations if relation.status in SEQUEL_STAGES}
    progress = {
        (row.subscription_id, row.sequel_id): row for row in SequelProgress.objects.filter(
            subscription_id__in=[subscription.pk for subscription in subscriptions], sequel_id__in=targets,
        )
    }
    recipients = [subscription.user_id for subscription in subscriptions]
    muted = set(NotificationPreference.objects.filter(
        user_id__in=recipients, sequels=False,
    ).values_list("user_id", flat=True))
    history = {
        (user, anime): stage for user, anime, stage in Notification.objects.filter(
            user_id__in=recipients, anime_id__in=targets, stage__isnull=False,
        ).values("user_id", "anime_id").annotate(max_stage=Max("stage")).values_list("user_id", "anime_id", "max_stage")
    }
    notices = []
    new = []
    advanced = []
    for subscription in subscriptions:
        for identifier, relation in targets.items():
            stage = SEQUEL_STAGES[relation.status]
            row = progress.get((subscription.pk, identifier))
            previous = max(row.stage if row else 0, history.get((subscription.user_id, identifier), 0))
            if stage > previous and subscription.baseline_ready and subscription.user_id not in muted:
                notices.append(Notification(
                    user_id=subscription.user_id, anime_id=identifier, stage=stage, created_at=observed_at,
                ))
            if row is None:
                new.append(SequelProgress(subscription=subscription, sequel_id=identifier, stage=max(stage, previous)))
            elif max(stage, previous) > row.stage:
                row.stage = max(stage, previous)
                advanced.append(row)
    SequelProgress.objects.bulk_create(new)
    SequelProgress.objects.bulk_update(advanced, ["stage"])
    if complete:
        SequelSubscription.objects.filter(
            pk__in=[subscription.pk for subscription in subscriptions], baseline_ready=False,
        ).update(baseline_ready=True)
    if notices:
        target_ids = {notice.anime_id for notice in notices}
        Anime.objects.bulk_create([
            Anime(pk=identifier, name=targets[identifier].title, status=targets[identifier].status, synced_at=observed_at)
            for identifier in sorted(target_ids)
        ], ignore_conflicts=True)
        Notification.objects.bulk_create(notices, ignore_conflicts=True)


def publish_relations(anime, raw, observed_at):
    """Apply one relationship snapshot while the source anime row is locked."""
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        return False
    if anime.sequels_synced_at and anime.sequels_synced_at > observed_at:
        return True
    entries = shikimori.relations(raw)
    previous_status = {
        (relation.related_id, relation.kind): relation.status for relation in anime.relations.all()
    }
    direct_ids = {
        shikimori.positive_id(item["anime"].get("id"))
        for item in raw if isinstance(item, dict) and item.get("relationKind") == DIRECT_SEQUEL
        and isinstance(item.get("anime"), dict)
    }
    observed_sequels = [
        AnimeRelation(source=anime, **entry) for entry in entries
        if entry["kind"] == DIRECT_SEQUEL and entry["related_id"] != anime.pk and entry["status"] in SEQUEL_STAGES
    ]
    complete = direct_ids - {anime.pk} == {relation.related_id for relation in observed_sequels}
    for entry in entries:
        if entry["status"] not in SEQUEL_STAGES:
            entry["status"] = previous_status.get((entry["related_id"], entry["kind"]), "")
    anime.relations.all().delete()
    AnimeRelation.objects.bulk_create([AnimeRelation(source=anime, **entry) for entry in entries])
    if complete:
        anime.sequels_synced_at = observed_at
        anime.save(update_fields=["sequels_synced_at"])

    subscriptions = list(SequelSubscription.objects.select_for_update(of=("self",)).filter(
        anime=anime, user__is_active=True,
    ).order_by("pk"))
    record_stages(subscriptions, observed_sequels, complete, observed_at)
    return complete
