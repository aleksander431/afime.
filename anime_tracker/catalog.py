import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import shikimori
from .models import Anime, CatalogGenre, CatalogPage
from .notice_delivery import record_episodes
from .sequel_delivery import publish_relations


PAGE_SIZE = 24
SUGGEST_LIMIT = 6
BROWSE_AGE = timedelta(hours=2)
SEARCH_AGE = timedelta(minutes=5)
GENRE_AGE = timedelta(days=1)
OUTAGE = "Shikimori временно недоступен."
PARTIAL = "Shikimori вернул часть данных."


@dataclass
class Listing:
    animes: list[Anime]
    fetched_at: datetime | None = None
    has_next: bool = False
    problem: str = ""


def cached_listing(page, problem=""):
    if page is None:
        return Listing([], problem=problem)
    animes = Anime.objects.in_bulk(page.anime_ids)
    return Listing(
        [animes[identifier] for identifier in page.anime_ids if identifier in animes],
        page.fetched_at, page.has_next, problem,
    )


def publish_genres(raw, now):
    genres = [
        CatalogGenre(shikimori_id=genre["id"], name=genre["name"], synced_at=now)
        for genre in shikimori.genres(raw) if genre["kind"] == "genre"
    ]
    if genres:
        CatalogGenre.objects.bulk_create(
            genres, update_conflicts=True, unique_fields=["shikimori_id"],
            update_fields=["name", "synced_at"],
        )


def metadata_at(row, now):
    fields = shikimori.metadata(row)
    if shikimori.SCHEDULE_KEYS.issubset(row):
        fields["schedule_synced_at"] = now
    elif fields.get("status") == Anime.Status.RELEASED and "episodes_aired" not in fields:
        fields["schedule_synced_at"] = None
    return fields


def publish_page(rows, now):
    found = {}
    for row in rows:
        identifier = shikimori.positive_id(row.get("id"))
        if identifier and identifier not in found:
            found[identifier] = metadata_at(row, now)
    records = {}
    with transaction.atomic():
        for identifier in sorted(found):
            records[identifier], _ = Anime.objects.update_or_create(
                pk=identifier, defaults={**found[identifier], "synced_at": now},
            )
            record_episodes(records[identifier], found[identifier], now)
    return [records[identifier] for identifier in found]


def list_animes(variables, dated=False, sort_search=False):
    fingerprint = json.dumps(
        [settings.SHIKIMORI_GRAPHQL_URL, shikimori.LIST_QUERY, variables, dated, sort_search], sort_keys=True,
    )
    key = hashlib.sha256(fingerprint.encode()).hexdigest()
    stored = CatalogPage.objects.filter(pk=key).first()
    now = timezone.now()
    age = SEARCH_AGE if variables.get("search") else BROWSE_AGE
    if stored and stored.fetched_at >= now - age:
        return cached_listing(stored)

    include_genres = not CatalogGenre.objects.filter(synced_at__gte=now - GENRE_AGE).exists()
    try:
        data, paths = shikimori.query(
            shikimori.LIST_QUERY, {**variables, "limit": PAGE_SIZE, "includeGenres": include_genres},
        )
        rows = shikimori.anime_rows(data, paths)
    except shikimori.ShikimoriError:
        return cached_listing(stored, OUTAGE)

    now = timezone.now()
    if include_genres and not any(path[0] == "genres" for path in paths):
        publish_genres(data.get("genres"), now)
    animes = publish_page(rows, now)
    partial = len(animes) != len(data["animes"]) or any(path[0] == "animes" for path in paths)
    if partial and stored:
        return cached_listing(stored, PARTIAL)

    if dated:
        animes = [anime for anime in animes if anime.aired_on]
    if sort_search:
        order_field = {"ranked": "score", "aired_on": "aired_on", "popularity": "popularity"}[variables["order"]]
        fallback = "" if order_field == "aired_on" else 0
        animes.sort(key=lambda anime: getattr(anime, order_field) or fallback, reverse=True)
    if variables.get("status") == Anime.Status.ANONS:
        animes.sort(key=lambda anime: bool(anime.aired_on), reverse=True)

    has_next = len(data["animes"]) == PAGE_SIZE
    if not partial:
        CatalogPage.objects.update_or_create(
            pk=key, defaults={"anime_ids": [anime.pk for anime in animes], "fetched_at": now, "has_next": has_next},
        )
    return Listing(animes, None if partial else now, has_next, PARTIAL if partial else "")


def suggest_animes(query):
    fingerprint = json.dumps([settings.SHIKIMORI_GRAPHQL_URL, query.casefold()])
    key = "shikimori:suggestions:" + hashlib.sha256(fingerprint.encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return cached

    problem = ""
    found = {}
    try:
        data, errors = shikimori.query(shikimori.SUGGEST_QUERY, {"search": query, "limit": SUGGEST_LIMIT})
        rows = shikimori.anime_rows(data, errors)
        problem = PARTIAL if errors else ""
        for row in rows:
            pk = shikimori.positive_id(row.get("id"))
            fields = shikimori.metadata(row)
            if pk and any(fields.get(field) for field in ("russian", "name", "english")):
                found.setdefault(pk, Anime(pk=pk, **fields))
    except shikimori.ShikimoriError:
        problem = OUTAGE

    animes = list(found.values())[:SUGGEST_LIMIT]
    remaining = SUGGEST_LIMIT - len(animes)
    if remaining:
        local = Anime.objects.filter(
            Q(russian__icontains=query) | Q(name__icontains=query) | Q(english__icontains=query)
            | Q(japanese__icontains=query) | Q(synonyms__icontains=query),
        ).exclude(pk__in=found).order_by("-popularity", "pk")[:remaining]
        animes.extend(local)
    result = Listing(animes, problem=problem)
    cache.set(key, result, 20 if problem else int(SEARCH_AGE.total_seconds()))
    return result


def get_anime(anime_id):
    previous = Anime.objects.filter(pk=anime_id).first()
    if previous and previous.details_synced_at and previous.details_synced_at >= timezone.now() - BROWSE_AGE:
        return previous, ""
    try:
        data, paths = shikimori.query(shikimori.DETAIL_QUERY, {"id": str(anime_id)})
        rows = shikimori.anime_rows(data, paths)
    except shikimori.ShikimoriError:
        return previous, OUTAGE
    row = next((row for row in rows if shikimori.positive_id(row.get("id")) == anime_id), None)
    if row is None:
        return previous, (PARTIAL if paths or previous else "")

    now = timezone.now()
    defaults = {**metadata_at(row, now), "synced_at": now}
    if not paths:
        defaults["details_synced_at"] = now
    with transaction.atomic():
        anime, _ = Anime.objects.update_or_create(pk=anime_id, defaults=defaults)
        record_episodes(anime, defaults, now)
        if "related" in row:
            publish_relations(anime, row["related"], now)
    return anime, PARTIAL if paths else ""


def related_cards(anime, *, refresh):
    relations = list(anime.relations.all())
    identifiers = sorted({relation.related_id for relation in relations})
    cards = Anime.objects.in_bulk(identifiers)
    missing = [
        identifier for identifier in identifiers
        if identifier not in cards or not cards[identifier].poster_url
        or (cards[identifier].score is None and cards[identifier].status != Anime.Status.ANONS)
    ]
    cache_key = f"shikimori:related-cards:{anime.pk}"
    if refresh and missing and cache.add(cache_key, True, timeout=60):
        try:
            for start in range(0, len(missing), 50):
                batch = missing[start:start + 50]
                data, paths = shikimori.query(shikimori.RELATED_CARDS_QUERY, {
                    "ids": ",".join(map(str, batch)),
                    "limit": len(batch),
                })
                rows = [
                    row for row in shikimori.anime_rows(data, paths)
                    if shikimori.positive_id(row.get("id")) in batch
                ]
                cards.update({card.pk: card for card in publish_page(rows, timezone.now())})
        except shikimori.ShikimoriError:
            pass
        else:
            cache.set(cache_key, True, timeout=int(BROWSE_AGE.total_seconds()))
    return [
        (relation, cards.get(relation.related_id) or Anime(pk=relation.related_id, name=relation.title, status=relation.status))
        for relation in relations
    ]
