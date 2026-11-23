from datetime import timedelta

from django.db import DatabaseError, connection
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import Anime, ListEntry
from .notifications import unread_for
from .playback import recent_resumable
from .schedule import display_timezone, event_for


def upcoming_for(user, local_now):
    start = local_now.date()
    end = start + timedelta(days=14)
    followed = ListEntry.objects.filter(user=user).values("anime_id")
    candidates = Anime.objects.filter(pk__in=followed).filter(
        Q(status=Anime.Status.ANONS, aired_on__range=(start.isoformat(), end.isoformat()))
        | Q(status=Anime.Status.ONGOING, next_episode_at__gt=local_now, next_episode_at__lt=local_now + timedelta(days=15)),
    )
    events = [event for anime in candidates if (event := event_for(anime, local_now)) and event.day and event.day <= end]
    return sorted(events, key=lambda event: (event.day, event.at is None, event.at, event.anime.title.casefold()))[:4]


@never_cache
@require_safe
def home(request):
    if not request.user.is_authenticated:
        return render(request, "accounts/home.html")
    user = request.user
    zone, auto_timezone = display_timezone(request)
    airing = list(Anime.objects.filter(status=Anime.Status.ONGOING).order_by("-popularity", "pk")[:9])
    recent = recent_resumable(user).select_related("state__anime")[:10]
    new_episodes = unread_for(user).filter(stage__isnull=True).select_related("anime")[:4]
    with timezone.override(zone):
        return render(request, "accounts/home.html", {
            "featured": airing[0] if airing else None, "airing": airing[1:], "recent": recent,
            "new_episode_notices": new_episodes, "upcoming": upcoming_for(user, timezone.localtime()),
            "auto_timezone": auto_timezone,
        })


@require_safe
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
