from datetime import timedelta
from time import time_ns

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection, transaction
from django.db.models import Case, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import episodes
from .calendar_titles import calendar_animes
from .models import Anime, AnimeRating, ListEntry, ProgressState, ViewingStatus
from .notifications import unread_for
from .playback import format_position, hide_resume, recent_resumable
from .schedule import display_timezone, event_for


def upcoming_for(user, local_now):
    start = local_now.date()
    end = start + timedelta(days=14)
    candidates = calendar_animes(user).filter(
        Q(status=Anime.Status.ANONS, aired_on__range=(start.isoformat(), end.isoformat()))
        | Q(status=Anime.Status.ONGOING, next_episode_at__gt=local_now, next_episode_at__lt=local_now + timedelta(days=15)),
    )
    events = [event for anime in candidates if (event := event_for(anime, local_now)) and event.day and event.day <= end]
    return sorted(events, key=lambda event: (event.day, event.at is None, event.at, event.anime.title.casefold()))[:4]


def resume_cards(user):
    recent = list(recent_resumable(user).select_related("state__anime")[:10])
    for episode in recent:
        episode.position_label = format_position(episode.position_seconds).zfill(5)
        episode.left_label = format_position(max(0, episode.duration_seconds - episode.position_seconds))
        episode.duration_label = format_position(episode.duration_seconds).zfill(5)
    return recent


def personal_rows(user, recent):
    entries = ListEntry.objects.filter(user=user)
    ratings = AnimeRating.objects.filter(user=user)
    planned = entries.filter(status=ViewingStatus.PLANNED).select_related("anime").order_by("-updated_at")
    rows = [("Из запланированного", [entry.anime for entry in planned[:12]])]

    def genres(anime):
        return {g["id"] for g in anime.genres if g.get("id") and g.get("kind", "genre") == "genre"}

    favorites = ratings.filter(value__gte=8).select_related("anime").order_by("-value", "-updated_at")
    seeds = [rating.anime for rating in favorites[:5]] + [item.state.anime for item in recent]
    seed = next((anime for anime in seeds if genres(anime)), None)
    if seed:
        wanted = genres(seed)
        candidates = (Anime.objects.exclude(status=Anime.Status.ANONS)
                      .exclude(pk__in=entries.values("anime")).exclude(pk__in=ratings.values("anime"))
                      .exclude(pk__in=ProgressState.objects.filter(user=user).values("anime"))
                      .order_by("-popularity", "pk").only("genres")[:300])
        matches = [(len(wanted & genres(a)), a.pk) for a in candidates]
        ids = [pk for count, pk in sorted(matches, key=lambda pair: -pair[0]) if count][:12]
        picks = Anime.objects.in_bulk(ids)
        rows.append((f"По жанрам «{seed.title}»", [picks[pk] for pk in ids if pk in picks]))
    return rows


@never_cache
@require_safe
def home(request, tv=False):
    if settings.LITE:
        from .lite import library
        return library(request, tv=tv) if request.user.is_authenticated else redirect("login")
    if not request.user.is_authenticated:
        return render(request, "accounts/home.html")
    user = request.user
    zone, auto_timezone = display_timezone(request)
    local_now = timezone.localtime(timezone.now(), zone)
    airing = list(Anime.objects.filter(status=Anime.Status.ONGOING).order_by("-popularity", "pk")[:9])
    featured = airing[:5]
    if featured:
        first = local_now.date().toordinal() % len(featured)
        featured = featured[first:] + featured[:first]
        airing.remove(featured[0])
    recent = resume_cards(user)
    resumes = {row.state.anime_id: row for row in recent_resumable(user).filter(
        state__anime__in=featured,
    ).select_related("state")}
    watched = {anime.pk: set() for anime in featured}
    for anime_id, number in ProgressState.objects.filter(
        user=user, anime__in=featured, episodes__watched=True,
    ).values_list("anime_id", "episodes__number"):
        watched[anime_id].add(number)
    for anime in featured:
        anime.resume = resumes.get(anime.pk)
        anime.next_episode = episodes.first_unwatched(watched[anime.pk], episodes.confirmed_episodes(anime))
    undo = request.session.get("resume_undo")
    # Keep the last undo visible across navigation for five minutes.
    if undo and time_ns() - undo[0] > 300_000_000_000:
        request.session.pop("resume_undo", None)
        undo = None
    new_episodes = unread_for(user).filter(stage__isnull=True).select_related("anime")[:4]
    with timezone.override(zone):
        return render(request, "accounts/home.html", {
            "personal_rows": personal_rows(user, recent), "tv": tv,
            "featured": featured, "airing": airing, "recent": recent, "undo": undo,
            "new_episode_notices": new_episodes, "upcoming": upcoming_for(user, local_now),
            "auto_timezone": auto_timezone,
        })


@never_cache
@login_required
@require_POST
def dismiss_resume(request, state_id=None):
    undo = request.session.get("resume_undo")
    if request.POST.get("undo"):
        if undo and request.POST["undo"] == str(undo[0]):
            request.session.pop("resume_undo", None)
            with transaction.atomic():
                for index in range(0, len(undo[1]), 200):
                    batch = undo[1][index:index + 200]
                    ProgressState.objects.filter(
                        user=request.user, pk__in=[pk for pk, _ in batch], resume_hidden_through_run=undo[0],
                    ).update(resume_hidden_through_run=Case(*(
                        When(pk=pk, then=Value(previous)) for pk, previous in batch
                    )))
    else:
        undo = hide_resume(request.user, state_id)
        if undo[1]:
            request.session["resume_undo"] = undo
    if request.headers.get("X-Afime-Fragment") == "resume":
        response = render(request, "accounts/resume_shelf.html", {
            "recent": resume_cards(request.user), "undo": request.session.get("resume_undo"),
        })
        response.headers["X-Afime-Fragment"] = "resume"
        return response
    return redirect("home")


@require_safe
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
