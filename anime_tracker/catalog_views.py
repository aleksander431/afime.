from django import forms
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseBadRequest, QueryDict
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import catalog, episodes, library, playback, schedule, shikimori
from .models import Anime, CatalogGenre, ListEntry, ViewingStatus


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

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("season") and not cleaned.get("year"):
            self.add_error("year", "Укажи год для выбранного сезона.")
        return cleaned

    def load_genre_choices(self):
        choices = sorted(CatalogGenre.objects.values_list("pk", "name"), key=lambda item: item[1].casefold())
        selected = self.cleaned_data.get("genre")
        if selected and not any(genre_id == selected for genre_id, _ in choices):
            choices.append((selected, f"Жанр №{selected}"))
        self.fields["genre"].widget.choices = [("", "Любой"), *choices]


def params_for(filters):
    params = QueryDict(mutable=True)
    for key, value in filters.items():
        if value and key != "page":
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
        listing = catalog.list_animes({
            "page": page,
            "order": filters["order"] or ("aired_on" if status == Anime.Status.ANONS else "popularity"),
            "kind": filters["kind"] or None,
            "status": status if status != "all" else None,
            "season": season_filter,
            "genre": str(filters["genre"]) if filters["genre"] else None,
            "search": search or None,
        }, dated=dated, sort_search=bool(search and filters["order"]))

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
        "filters_in_use": not valid or any(filters.get(key) for key in ("kind", "genre", "year", "season", "dated")),
        "next_page": next_page,
    }, status=503 if listing.problem == catalog.OUTAGE and listing.fetched_at is None else 200)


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
    resume_episode = playback.recent_resumable(request.user).filter(state__anime=anime).first() if anime else None
    with timezone.override(zone):
        return render(request, "catalog/detail.html", {
            "anime": anime, "problem": problem, "release_event": event, "auto_timezone": auto_timezone,
            "resume_episode": resume_episode,
            "related_cards": catalog.related_cards(anime, refresh=not problem) if anime else (),
            **(library.personal_context(request.user, anime) if anime else {}),
            **(episodes.panel_context(request.user, anime, request.GET.get("episodes_page")) if anime else {}),
        }, status=200 if anime else 503)
