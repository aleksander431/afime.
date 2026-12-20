import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .models import Anime, EpisodeProgress, ListEntry, ProgressState, ViewingStatus
from .shikimori import positive_id


MAX_EPISODE = 10000
PAGE_SIZE = 32
WATCHING = (ViewingStatus.WATCHING, ViewingStatus.REWATCHING)


def total_episodes(anime):
    return 1 if anime.kind == Anime.Kind.MOVIE else min(anime.episodes or 0, MAX_EPISODE)


def confirmed_episodes(anime):
    total = total_episodes(anime)
    aired = anime.episodes_aired or (total if anime.status == Anime.Status.RELEASED else 0)
    return min(aired, total or MAX_EPISODE)


def first_unwatched(watched, limit):
    return next((number for number in range(1, limit + 1) if number not in watched), None)


def locked_state(owner, anime_id):
    return ProgressState.objects.select_for_update().get_or_create(user=owner, anime_id=anime_id)[0]


def advance(state):
    state.version += 1
    state.save(update_fields=["version"])


def clear_progress(owner, anime_id):
    state = locked_state(owner, anime_id)
    state.episodes.all().delete()
    state.version += 1
    state.playback_generation += 1
    state.save(update_fields=["version", "playback_generation"])


@dataclass(frozen=True)
class Marks:
    watched: set
    version: int = 0


def marks_for(owner, anime):
    state = ProgressState.objects.filter(user=owner, anime=anime).prefetch_related("episodes").first()
    return Marks({record.number for record in state.episodes.all() if record.watched}, state.version) if state else Marks(set())


def panel_context(owner, anime, page_number=None):
    marks = marks_for(owner, anime)
    total = total_episodes(anime)
    confirmed = confirmed_episodes(anime)
    display_limit = max(total, confirmed, max(marks.watched, default=0))
    page = Paginator(range(1, display_limit + 1), PAGE_SIZE).get_page(page_number)
    status = ListEntry.objects.filter(user=owner, anime=anime).values_list("status", flat=True).first()
    complete = (
        total and anime.status == Anime.Status.RELEASED
        and first_unwatched(marks.watched, total) is None and status != ViewingStatus.COMPLETED
    )
    return {
        "anime": anime, "episode_marks": marks, "episode_page": page,
        "episode_total": total, "episode_confirmed": confirmed,
        "episode_next": first_unwatched(marks.watched, confirmed),
        "episode_max": total or MAX_EPISODE, "offer_complete": complete,
    }


def list_progress(owner, page):
    marked = {}
    rows = EpisodeProgress.objects.filter(
        state__user=owner, state__anime_id__in=[anime.pk for anime in page], watched=True,
    ).values_list("state__anime_id", "number")
    for anime_id, number in rows:
        marked.setdefault(anime_id, set()).add(number)
    for anime in page:
        watched = marked.get(anime.pk, set())
        anime.watched_count = len(watched)
        anime.next_episode = (
            first_unwatched(watched, confirmed_episodes(anime)) if anime.my_status in WATCHING else None
        )


def edit_marks(owner, anime, operation, number, version=None):
    if number > (total_episodes(anime) or MAX_EPISODE) and operation != "clear":
        return 400, "Номер выходит за пределы известных серий.", False
    with transaction.atomic():
        state = locked_state(owner, anime.pk)
        if operation == "through":
            if version != state.version:
                return 409, "Отметки уже изменились. Проверьте их и повторите действие.", False
            existing = state.episodes.filter(number__lte=number)
            numbers = set(existing.values_list("number", flat=True))
            updated = existing.filter(watched=False).update(watched=True)
            additions = [EpisodeProgress(state=state, number=n) for n in range(1, number + 1) if n not in numbers]
            if additions:
                EpisodeProgress.objects.bulk_create(additions)
            changed = bool(additions or updated)
        elif operation == "mark":
            _, changed = state.episodes.get_or_create(number=number)
            if not changed:
                changed = bool(state.episodes.filter(number=number, watched=False).update(watched=True))
        else:
            changed = bool(state.episodes.filter(number=number).filter(
                Q(watched=True) | Q(finished=True),
            ).update(watched=False, finished=False))
        if changed:
            advance(state)
    return 200, "", changed


@never_cache
@login_required
@require_POST
def change(request, anime_id):
    if not positive_id(anime_id):
        raise Http404
    anime = get_object_or_404(Anime, pk=anime_id)
    button = request.POST.get("episode_action", "")
    if button:
        operation, _, number_value = button.partition(":")
    else:
        operation, number_value = request.POST.get("operation", ""), request.POST.get("number", "")
    number = positive_id(number_value)
    if operation not in {"mark", "clear", "through"} or not number or number > MAX_EPISODE:
        status, error, changed = 400, "Укажите допустимый номер серии.", False
    else:
        version = request.POST.get("version", "")
        version = int(version) if re.fullmatch(r"[0-9]{1,19}", version) else None
        status, error, changed = edit_marks(request.user, anime, operation, number, version)

    from_list = request.POST.get("back") == "list"
    if request.headers.get("X-Afime-Fragment") == "episodes":
        context = panel_context(request.user, anime, request.POST.get("episode_page"))
        from .playback import detail_resume
        response = render(request, "library/episodes.html", {
            **context, "episode_error": error, "refresh_actions": True,
            "resume_episode": detail_resume(request.user, anime),
        }, status=status)
        response.headers["X-Afime-Fragment"] = "episodes"
        return response
    if status == 200:
        if from_list:
            if operation == "mark" and changed:
                request.session["episode_undo"] = [anime.pk, number]
            elif operation == "clear" and request.session.get("episode_undo") == [anime.pk, number]:
                request.session.pop("episode_undo", None)
            target = reverse("my-list")
            try:
                previous = urlsplit(request.POST.get("next", ""))
            except ValueError:
                previous = None
            if previous and not previous.netloc and not previous.scheme and previous.path == target and previous.query:
                target += "?" + previous.query
            return redirect(target)
        page = request.POST.get("episode_page", "")
        suffix = f"?episodes_page={page}" if re.fullmatch(r"[0-9]{1,4}", page) else ""
        return redirect(reverse("anime-detail", args=[anime.pk]) + suffix + "#my-episodes")
    return render(request, "library/episode_error.html", {"anime": anime, "error": error}, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def restart(request, anime_id):
    if not positive_id(anime_id):
        raise Http404
    entries = ListEntry.objects.filter(user=request.user, anime_id=anime_id, status=ViewingStatus.REWATCHING)
    if request.method == "POST":
        if request.POST.get("confirm") != "1":
            return HttpResponseBadRequest("Подтвердите сброс отметок.")
        with transaction.atomic():
            get_object_or_404(entries.select_for_update())
            clear_progress(request.user, anime_id)
        if request.session.get("episode_undo", [None])[0] == anime_id:
            request.session.pop("episode_undo", None)
        return redirect(reverse("anime-detail", args=[anime_id]) + "#my-episodes")
    entry = get_object_or_404(entries.select_related("anime"))
    return render(request, "library/restart.html", {"anime": entry.anime})
