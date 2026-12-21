from urllib.parse import urlencode, urlsplit

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Subquery
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import episodes
from .list_paging import editable_batch
from .models import Anime, AnimeRating, Bookmark, ListEntry, SequelSubscription, ViewingStatus
from .notice_delivery import FOLLOWED_STATUSES
from .sequel_delivery import direct_relations
from .shikimori import positive_id


TABS = [("all", "Все"), *ViewingStatus.choices, ("bookmarks", "Закладки")]
PAGE_SIZE = 24
RATING_VALUES = range(1, 11)


class ListFilters(forms.Form):
    tab = forms.ChoiceField(choices=TABS, required=False, widget=forms.HiddenInput)
    q = forms.CharField(
        label="Название аниме", max_length=150, required=False,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": "Название аниме"}),
    )
    order = forms.ChoiceField(
        label="Сортировка",
        choices=[
            ("title", "По названию"),
            ("recent", "Недавно смотрел"),
            ("rating_desc", "Сначала высокие оценки"),
            ("rating_asc", "Сначала низкие оценки"),
        ],
        required=False,
        initial="title",
    )
    new_episodes = forms.BooleanField(label="Есть новые серии", required=False)


class StatusForm(forms.Form):
    status = forms.ChoiceField(choices=ViewingStatus.choices)


class BookmarkForm(forms.Form):
    bookmarked = forms.TypedChoiceField(
        choices=[("0", "Снять закладку"), ("1", "Добавить закладку")], coerce=int,
    )


class RatingForm(forms.Form):
    rating = forms.TypedChoiceField(
        choices=[("none", "Без оценки"), *((number, str(number)) for number in RATING_VALUES)],
        coerce=lambda value: None if value == "none" else int(value),
    )


def set_status(owner, anime, status):
    with transaction.atomic():
        entry, created = ListEntry.objects.select_for_update().get_or_create(
            user=owner, anime=anime, defaults={"status": status},
        )
        if not created and entry.status != status:
            changes = {"status": status, "version": F("version") + 1, "updated_at": timezone.now()}
            if status in FOLLOWED_STATUSES and entry.status not in FOLLOWED_STATUSES:
                changes["episode_watermark"] = None
            ListEntry.objects.filter(pk=entry.pk).update(**changes)


def set_bookmark(owner, anime, bookmarked):
    if bookmarked:
        Bookmark.objects.get_or_create(user=owner, anime=anime)
    else:
        Bookmark.objects.filter(user=owner, anime=anime).delete()


def set_rating(owner, anime, rating):
    if rating is None:
        AnimeRating.objects.filter(user=owner, anime=anime).delete()
        return
    with transaction.atomic():
        entry, created = AnimeRating.objects.select_for_update().get_or_create(
            user=owner, anime=anime, defaults={"value": rating},
        )
        if not created and entry.value != rating:
            entry.value = rating
            entry.save(update_fields=["value", "updated_at"])


ACTIONS = {
    "status": (StatusForm, "status", set_status),
    "bookmark": (BookmarkForm, "bookmarked", set_bookmark),
    "rating": (RatingForm, "rating", set_rating),
}


def personal_context(owner, anime):
    status = ListEntry.objects.filter(user=owner, anime=anime).values_list("status", flat=True).first()
    rating = AnimeRating.objects.filter(user=owner, anime=anime).values_list("value", flat=True).first()
    following = SequelSubscription.objects.filter(user=owner, anime=anime).exists()
    return {
        "list_status": status,
        "bookmarked": Bookmark.objects.filter(user=owner, anime=anime).exists(),
        "status_choices": ViewingStatus.choices,
        "rating_values": RATING_VALUES,
        "personal_rating": rating,
        "following_sequels": following,
        "sequel_links": direct_relations().filter(source=anime) if following or status == ViewingStatus.COMPLETED else (),
    }


def list_animes(owner, tab, query, order):
    entries = ListEntry.objects.filter(user=owner)
    if tab == "bookmarks":
        selected = Bookmark.objects.filter(user=owner)
    elif tab == "all":
        selected = entries
    else:
        selected = entries.filter(status=tab)

    ratings = AnimeRating.objects.filter(user=owner, anime_id=OuterRef("pk"))
    animes = Anime.objects.filter(pk__in=selected.values("anime_id")).only(
        "shikimori_id", "name", "russian", "english", "japanese", "synonyms", "kind", "poster_url",
        "episodes", "episodes_aired", "status", "score",
    ).annotate(
        my_status=Subquery(entries.filter(anime_id=OuterRef("pk")).values("status")),
        my_rating=Subquery(ratings.values("value")),
    )

    if order == "recent":
        from .models import EpisodeProgress

        last = EpisodeProgress.objects.filter(
            state__user=owner, state__anime_id=OuterRef("pk"),
        ).values("state_id").annotate(at=Max("last_played_at")).values("at")
        animes = animes.annotate(last_play=Subquery(last))
    query = query.casefold()
    matches = [
        anime for anime in animes
        if not query or any(query in title.casefold() for title in (anime.title, *anime.other_titles))
    ]
    matches.sort(key=lambda anime: (anime.title.casefold(), anime.pk))
    if order == "recent":
        matches.sort(key=lambda anime: (anime.last_play is not None, anime.last_play), reverse=True)
    elif order == "rating_asc":
        matches.sort(key=lambda anime: (anime.my_rating is None, anime.my_rating or 0))
    elif order == "rating_desc":
        matches.sort(key=lambda anime: (anime.my_rating is None, -(anime.my_rating or 0)))
    return matches


@never_cache
@login_required
@require_safe
def my_list(request):
    form = ListFilters(request.GET or None)
    valid = form.is_valid() if form.is_bound else True
    filters = form.cleaned_data if form.is_bound else {}
    query = filters.get("q") or ""
    tab = filters.get("tab") or "all"
    order = filters.get("order") or "title"
    new_only = filters.get("new_episodes")
    matches = list_animes(request.user, tab, query, order) if valid else []
    if new_only:
        episodes.list_progress(request.user, matches)
        matches = [anime for anime in matches if anime.next_episode]
    page = Paginator(matches, PAGE_SIZE).get_page(request.GET.get("page"))
    fragment = request.headers.get("X-Afime-Fragment") == "library"
    items, has_next = editable_batch(request, page) if fragment else (page.object_list, page.has_next())
    if not new_only:
        episodes.list_progress(request.user, items)
    labels = dict(ViewingStatus.choices)
    undo = request.session.get("episode_undo")
    for anime in items:
        anime.card_list_status = labels.get(anime.my_status, "")
        anime.undo_episode = undo[1] if undo and undo[0] == anime.pk else None

    def link(**changes):
        params = {"tab": tab, "q": query, "order": order, **changes}
        if new_only:
            params["new_episodes"] = "1"
        return "?" + urlencode(params)

    context = {
        "tab": tab,
        "page": page,
        "items": items,
        "status_choices": ViewingStatus.choices,
        "list_start": max(0, page.start_index() - 1),
        "next_page": link(page=page.number + 1) if has_next else None,
    }
    if fragment:
        response = render(request, "library/batch.html", context)
        response.headers["X-Afime-Fragment"] = "library"
        return response

    counts = dict(ListEntry.objects.filter(user=request.user).values_list("status").annotate(n=Count("pk")))
    counts["all"] = sum(counts.values())
    counts["bookmarks"] = Bookmark.objects.filter(user=request.user).count()
    return render(request, "library/list.html", {
        **context,
        "form": form,
        "filters_active": bool(query or new_only or order != "title"),
        "tabs": [(label, link(tab=value), tab == value, counts.get(value, 0)) for value, label in TABS],
    })


@never_cache
@login_required
@require_POST
def change_personal(request, anime_id):
    action = ACTIONS.get(request.POST.get("action"))
    if not action:
        return HttpResponseBadRequest("Неизвестное действие.")
    if not positive_id(anime_id):
        raise Http404
    anime = get_object_or_404(Anime, pk=anime_id)
    form_type, name, save = action
    form = form_type(request.POST)
    wants_fragment = request.headers.get("X-Afime-Fragment") == "personal"
    valid = form.is_valid()
    if valid:
        save(request.user, anime, form.cleaned_data[name])
        if name == "bookmarked" and request.headers.get("X-Afime-Fragment") == "list-action":
            return HttpResponse(status=204)
        if not wants_fragment:
            if name == "status" and request.POST.get("back") == "library":
                return redirect(list_return(request.POST.get("next")) or reverse("my-list"))
            if name == "bookmarked" and request.POST.get("back") == "bookmarks":
                return redirect(list_return(request.POST.get("next")) or reverse("my-list") + "?tab=bookmarks")
            return redirect(reverse("anime-detail", args=[anime.pk]) + "#my-anime")
    context = {
        "anime": anime,
        **personal_context(request.user, anime),
        f"{name}_form": form,
    }
    if wants_fragment:
        response = render(request, "library/actions.html", context, status=200 if valid else 400)
        response.headers["X-Afime-Fragment"] = "personal"
        return response
    return render(request, "catalog/detail.html", {**context, "now": timezone.now()}, status=400)


def list_return(value):
    try:
        target = urlsplit(value or "")
    except ValueError:
        return ""
    if target.scheme or target.netloc or target.path != reverse("my-list"):
        return ""
    return target.path + ("?" + target.query if target.query else "")


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def remove_entry(request, anime_id):
    if not positive_id(anime_id):
        raise Http404
    entries = ListEntry.objects.filter(user=request.user, anime_id=anime_id)
    back = list_return(request.POST.get("next") if request.method == "POST" else request.GET.get("next"))
    if request.method == "POST" and request.POST.get("confirm") == "1":
        with transaction.atomic():
            entry = entries.select_for_update().first()
            if entry:
                episodes.clear_progress(request.user, anime_id)
                entry.delete()
        if request.session.get("episode_undo", [None])[0] == anime_id:
            request.session.pop("episode_undo", None)
        if request.headers.get("X-Afime-Fragment") == "list-action":
            return HttpResponse(status=204)
        return redirect(back or reverse("my-list"))
    entry = get_object_or_404(entries.select_related("anime"))
    return render(request, "library/remove.html", {"anime": entry.anime, "list_return": back},
                  status=400 if request.method == "POST" else 200)
