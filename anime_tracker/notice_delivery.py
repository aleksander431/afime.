from django.db.models import Max, Q

from .episodes import confirmed_episodes
from .models import Anime, ListEntry, Notification, NotificationPreference, ViewingStatus


FOLLOWED_STATUSES = (
    ViewingStatus.PLANNED, ViewingStatus.WATCHING, ViewingStatus.ON_HOLD, ViewingStatus.REWATCHING,
)


def episodes_enabled(user):
    return NotificationPreference.objects.filter(user=user).values_list(
        "new_episodes", flat=True,
    ).first() is not False


def record_episodes(anime, fields, observed_at):
    """Record a source observation while the anime row is locked."""
    status = fields.get("status")
    if status not in Anime.Status.values or "episodes_aired" not in fields:
        return
    if status == Anime.Status.ANONS:
        if fields["episodes_aired"] != 0:
            return
        count = 0
    elif status == Anime.Status.RELEASED and not fields["episodes_aired"]:
        if not fields.get("episodes") and anime.kind != Anime.Kind.MOVIE:
            return
        count = confirmed_episodes(anime)
    elif fields["episodes_aired"] is not None:
        count = confirmed_episodes(anime)
    else:
        return

    entries = list(ListEntry.objects.select_for_update().filter(anime=anime).filter(
        Q(episode_watermark__isnull=True) | Q(episode_watermark__lt=count),
    ).order_by("pk"))
    if not entries:
        return
    muted = set(NotificationPreference.objects.filter(
        user_id__in=[entry.user_id for entry in entries], new_episodes=False,
    ).values_list("user_id", flat=True))
    previous_notifications = dict(Notification.objects.filter(
        anime=anime, stage__isnull=True,
        user_id__in=[entry.user_id for entry in entries if entry.episode_watermark is None],
    ).values("user_id").annotate(last=Max("last_episode")).values_list("user_id", "last"))

    notices = []
    for entry in entries:
        watermark = entry.episode_watermark
        if watermark is None:
            entry.episode_watermark = max(count, previous_notifications.get(entry.user_id, 0))
            continue
        if entry.user_id not in muted and entry.status in FOLLOWED_STATUSES:
            notices.append(Notification(
                user_id=entry.user_id, anime=anime, first_episode=watermark + 1,
                last_episode=count, created_at=observed_at,
            ))
        entry.episode_watermark = count
    Notification.objects.bulk_create(notices, ignore_conflicts=True)
    ListEntry.objects.bulk_update(entries, ["episode_watermark"])
