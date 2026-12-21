from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import catalog, episodes, library, playback, schedule, shikimori
from .models import Anime, AnimeRating, CatalogGenre, ListEntry, ViewingStatus


TABS = (
    (Anime.Status.ONGOING, "Сейчас выходит"),
    (Anime.Status.ANONS, "Скоро"),
    (Anime.Status.RELEASED, "Завершённые"),
    ("all", "Все"),
)


class CatalogFilters(forms.Form):
    q = forms.CharField(
        label="Название аниме", max_length=150, required=False,
        widget=forms.TextInput(attrs={"type": "search", "placeholder": "Название аниме", "form": "catalog-filters"}),
    )
    status = forms.ChoiceField(choices=TABS, required=False, widget=forms.HiddenInput)
    kind = forms.ChoiceField(label="Формат", choices=[("", "Любой"), *Anime.Kind.choices], required=False)
    genre = forms.IntegerField(label="Жанр", min_value=1, max_value=2**31 - 1, required=False, widget=forms.Select)
    season = forms.ChoiceField(
        label="Сезон",
        choices=[("", "Любой"), ("winter", "Зима"), ("spring", "Весна"), ("summer", "Лето"), ("fall", "Осень")],
        required=False,
    )
    year = forms.IntegerField(
        label="Год", min_value=1900, max_value=2100, required=False,
        widget=forms.NumberInput(attrs={"placeholder": "Любой"}),
    )
    order = forms.ChoiceField(
        label="Сортировка",
        choices=[("", "По умолчанию"), ("popularity", "По популярности"), ("ranked", "По рейтингу"),
                 ("aired_on", "По дате начала")],
        required=False, widget=forms.Select(attrs={"form": "catalog-filters"}),
    )
    dated = forms.BooleanField(label="С датой премьеры", required=False)
    page = forms.IntegerField(min_value=1, max_value=1000, required=False, widget=forms.HiddenInput)

    include = forms.MultipleChoiceField(label="Обязательные жанры", required=False, widget=forms.CheckboxSelectMultiple)
    exclude = forms.MultipleChoiceField(label="Исключить жанры", required=False, widget=forms.CheckboxSelectMultiple)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("season") and not cleaned.get("year"):
            self.add_error("year", "Укажи год для выбранного сезона.")
        required = set(cleaned.get("include", []))
        if cleaned.get("genre"):
            required.add(str(cleaned["genre"]))
        if required.intersection(cleaned.get("exclude", [])):
            self.add_error("exclude", "Один и тот же жанр нельзя выбрать и исключить.")
        return cleaned

    def load_genre_choices(self):
        choices = sorted(CatalogGenre.objects.values_list("pk", "name"), key=lambda item: item[1].casefold())
        selected = getattr(self, "cleaned_data", {}).get("genre")
        if selected and not any(genre_id == selected for genre_id, _ in choices):
            choices.append((selected, f"Жанр №{selected}"))
        self.fields["include"].choices = choices
        self.fields["exclude"].choices = choices
        self.fields["genre"].widget.choices = [("", "Любой"), *choices]


def params_for(filters):
    params = QueryDict(mutable=True)
    for key, value in filters.items():
        if value and key != "page":
            if isinstance(value, list):
                params.setlist(key, value)
            else:
                params[key] = value
    return params


def with_params(params, **changes):
    params = params.copy()
    for key, value in changes.items():
        if value == "":
            params.pop(key, None)
        else:
            params[key] = value
    return "?" + params.urlencode()


@never_cache
@login_required
@require_safe
def suggestions(request):
    query = " ".join(request.GET.get("q", "").split())
    if not 2 <= len(query) <= 150:
        return HttpResponseBadRequest()
    response = render(request, "catalog/suggestions.html", {"listing": catalog.suggest_animes(query)})
    response.headers["X-Afime-Fragment"] = "search"
    return response


@never_cache
@login_required
@require_safe
def browse(request):
    fragment = request.headers.get("X-Afime-Fragment") == "catalog"
    form = CatalogFilters(request.GET)
    listing = catalog.Listing([])
    status = Anime.Status.ONGOING
    page = 1
    if request.GET.get("include") or request.GET.get("exclude"):
        form.load_genre_choices()
    valid = form.is_valid()
    filters = form.cleaned_data
    if valid:
        search = filters["q"]
        status = filters["status"] or ("all" if search else Anime.Status.ONGOING)
        page = filters["page"] or 1
        year = filters["year"]
        season = filters["season"]
        dated = filters["dated"] and status == Anime.Status.ANONS
        season_filter = f"{season}_{year}" if season else str(year) if year else None
        if dated and not season_filter:
            season_filter = "1900_2100"
        primary = str(filters["genre"]) if filters["genre"] else next(iter(filters["include"]), None)
        listing = catalog.list_animes({
            "page": page,
            "order": filters["order"] or ("aired_on" if status == Anime.Status.ANONS else "popularity"),
            "kind": filters["kind"] or None,
            "status": status if status != "all" else None,
            "season": season_filter,
            "genre": primary,
            "search": search or None,
        }, dated=dated, sort_search=bool(search and filters["order"]))

        wanted = set(map(int, filters["include"]))
        blocked = set(map(int, filters["exclude"]))
        if wanted or blocked:
            def matches(anime):
                genres = {g["id"] for g in anime.genres}
                return wanted <= genres and not blocked.intersection(genres)

            listing.animes = [item for item in listing.animes if matches(item)]

    personal_statuses = dict(ListEntry.objects.filter(
        user=request.user, anime_id__in=[anime.pk for anime in listing.animes],
    ).values_list("anime_id", "status"))
    for anime in listing.animes:
        if personal_status := personal_statuses.get(anime.pk):
            anime.card_list_status = ViewingStatus(personal_status).label
    params = params_for(filters)
    next_page = with_params(params, page=page + 1) if listing.has_next and page < 1000 else None
    if fragment:
        response = render(request, "catalog/batch.html", {
            "listing": listing, "next_page": next_page, "fragment": True,
        }, status=400 if not valid else 503 if listing.problem and listing.fetched_at is None else 200)
        response.headers["X-Afime-Fragment"] = "catalog"
        return response

    form.load_genre_choices()
    tabs = [(label, with_params(params, status=key, dated=""), key == status) for key, label in TABS]
    return render(request, "catalog/browse.html", {
        "form": form,
        "valid": valid,
        "listing": listing,
        "tabs": tabs,
        "status": status,
        "filters_in_use": not valid or any(
            filters.get(key) for key in ("kind", "genre", "include", "exclude", "year", "season", "dated")
        ),
        "next_page": next_page,
    }, status=503 if listing.problem == catalog.OUTAGE and listing.fetched_at is None else 200)


def suggestions_for_card(user, anime, related):
    def genres(item):
        return {g["id"] for g in item.genres if g.get("kind") == "genre"}

    current = genres(anime)
    favorites = AnimeRating.objects.filter(user=user, value__gte=8).order_by(
        "-value", "-updated_at",
    ).values_list("anime__genres", flat=True)[:20]
    preferred = {g["id"] for group in favorites for g in group if g.get("kind") == "genre"}
    if not current and not preferred:
        return [], []
    # Rank a bounded sample from the local catalog without a new remote request.
    candidates = Anime.objects.exclude(pk__in=[anime.pk, *(card.pk for _, card in related)]).exclude(
        genres=[],
    ).exclude(poster_url="").only(
        "name", "russian", "english", "poster_url", "genres", "score", "kind", "status", "episodes",
        "episodes_aired", "aired_on",
    ).order_by("-synced_at", "pk")[:300]
    pool = [(item, genres(item)) for item in candidates]

    def ranked(target, skip):
        matches = [(item, len(ids & target)) for item, ids in pool if item.pk not in skip and ids & target]
        matches.sort(key=lambda pair: (pair[1], pair[0].score or 0), reverse=True)
        return [item for item, _ in matches[:8]]

    similar = ranked(current, set())
    if not preferred:
        return similar, []
    skip = {item.pk for item in similar}
    ids = [item.pk for item, _ in pool]
    for model in (ListEntry, AnimeRating):
        skip.update(model.objects.filter(user=user, anime_id__in=ids).values_list("anime_id", flat=True))
    return similar, ranked(preferred, skip)


@never_cache
@login_required
@require_safe
def detail(request, anime_id):
    if not shikimori.positive_id(anime_id):
        raise Http404
    anime, problem = catalog.get_anime(anime_id)
    if anime is None and not problem:
        raise Http404
    zone, auto_timezone = schedule.display_timezone(request)
    event = schedule.event_for(anime, timezone.localtime(timezone.now(), zone)) if anime else None
    resume_episode = playback.detail_resume(request.user, anime) if anime else None
    related = list(catalog.related_cards(anime, refresh=not problem)) if anime else []
    related.sort(key=lambda pair: pair[1].aired_on or "9999")
    similar, recommended = suggestions_for_card(request.user, anime, related) if anime else ([], [])
    with timezone.override(zone):
        return render(request, "catalog/detail.html", {
            "anime": anime, "problem": problem, "release_event": event, "auto_timezone": auto_timezone,
            "resume_episode": resume_episode,
            "related_cards": related, "similar": similar, "recommended": recommended,
            **(library.personal_context(request.user, anime) if anime else {}),
            **(episodes.panel_context(request.user, anime, request.GET.get("episodes_page")) if anime else {}),
        }, status=200 if anime else 503)


@never_cache
@login_required
@require_POST
def plan(request, anime_id):
    anime = get_object_or_404(Anime, pk=anime_id)
    entry, _ = ListEntry.objects.get_or_create(
        user=request.user, anime=anime, defaults={"status": ViewingStatus.PLANNED},
    )
    if request.headers.get("X-Afime-Fragment") == "plan":
        return JsonResponse({"status": entry.get_status_display()})
    return redirect("anime-detail", anime_id=anime.pk)
