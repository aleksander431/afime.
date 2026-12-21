import json
from datetime import UTC, date, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from math import ceil
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .media_services import SEARCH_HEADERS, opener


SCHEDULE_FIELDS = """
    status episodes episodesAired nextEpisodeAt
    airedOn { year month day }
"""
SCHEDULE_KEYS = {"status", "episodes", "episodesAired", "nextEpisodeAt", "airedOn"}
SCHEDULE_QUERY = """
query EpisodeSchedule($ids: String!, $limit: PositiveInt!) {
    animes(ids: $ids, limit: $limit) { id """ + SCHEDULE_FIELDS + """ }
}
"""
RELATIONS_FIELD = """
    related { relationKind relationText anime { id name russian english status } }
"""
SEQUELS_QUERY = """
query SequelStatus($ids: String!, $limit: PositiveInt!) {
    animes(ids: $ids, limit: $limit) { id """ + RELATIONS_FIELD + """ }
}
"""
ANIME_FIELDS = """
    id name russian english japanese kind url season score
    poster { mainUrl }
    statusesStats { count }
""" + SCHEDULE_FIELDS
LIST_QUERY = """
query Catalog(
    $page: PositiveInt!, $limit: PositiveInt!, $order: OrderEnum!,
    $kind: AnimeKindString, $status: AnimeStatusString, $season: SeasonString,
    $genre: String, $search: String, $includeGenres: Boolean!
) {
    animes(
        page: $page, limit: $limit, order: $order, kind: $kind, status: $status,
        season: $season, genre: $genre, search: $search
    ) { """ + ANIME_FIELDS + """
        genres { id name russian kind }
    }
    genres(entryType: Anime) @include(if: $includeGenres) { id name russian kind }
}
"""
SUGGEST_QUERY = """
query AnimeSuggestions($search: String!, $limit: PositiveInt!) {
    animes(search: $search, limit: $limit, order: popularity) {
        id name russian english kind
        airedOn { year month day }
        poster { mainUrl }
    }
}
"""
DETAIL_QUERY = """
query AnimeCard($id: String!) {
    animes(ids: $id, limit: 1) {
        """ + ANIME_FIELDS + """
        releasedOn { year month day }
        description synonyms duration
        studios { name }
        screenshots { originalUrl }
        genres { id name russian kind }
        """ + RELATIONS_FIELD + """
    }
}
"""
RELATED_CARDS_QUERY = """
query RelatedCards($ids: String!, $limit: PositiveInt!) {
    animes(ids: $ids, limit: $limit) { """ + ANIME_FIELDS + """ }
}
"""
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT = 4


class ShikimoriError(Exception):
    def __init__(self, *, rate_limited=False, retry_seconds=None):
        super().__init__()
        self.rate_limited = rate_limited
        self.retry_seconds = retry_seconds


def retry_after(value):
    if value:
        try:
            return max(1, int(value))
        except ValueError:
            try:
                target = parsedate_to_datetime(value)
                return max(1, int((target - timezone.now()).total_seconds()) + 1)
            except (ValueError, TypeError, OverflowError):
                pass
    return 60


def query(document, variables):
    url = settings.SHIKIMORI_GRAPHQL_URL
    cooldown = f"shikimori:cooldown:{url}"
    if not url:
        raise ShikimoriError
    if deadline := cache.get(cooldown):
        raise ShikimoriError(
            rate_limited=True, retry_seconds=max(1, ceil((deadline - timezone.now()).total_seconds())),
        )
    request = Request(
        url, data=json.dumps({"query": document, "variables": variables}).encode(),
        headers={**SEARCH_HEADERS, "Content-Type": "application/json"},
    )
    for attempt in range(2):
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
            break
        except HTTPError as error:
            http_status = error.code
            delay = None
            if http_status == 429:
                delay = retry_after(error.headers.get("Retry-After") if error.headers else None)
                cache.set(cooldown, timezone.now() + timedelta(seconds=delay), timeout=delay)
            error.close()
            if http_status not in (502, 503, 504) or attempt:
                raise ShikimoriError(rate_limited=http_status == 429, retry_seconds=delay) from error
        except (HTTPException, OSError) as error:
            if attempt:
                raise ShikimoriError from error
        sleep(0.25)

    if len(body) > MAX_RESPONSE_BYTES:
        raise ShikimoriError
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as error:
        raise ShikimoriError from error
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ShikimoriError
    errors = payload.get("errors", [])
    paths = [item.get("path") for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
    if errors and (not paths or not all(isinstance(path, list) and path for path in paths)):
        raise ShikimoriError
    return data, paths


def anime_rows(data, error_paths):
    raw = data.get("animes")
    if not isinstance(raw, list):
        raise ShikimoriError
    bad_fields = {}
    for path in error_paths:
        if path[0] == "animes" and len(path) > 2 and type(path[1]) is int and isinstance(path[2], str):
            bad_fields.setdefault(path[1], set()).add(path[2])
    return [
        {key: value for key, value in row.items() if key not in bad_fields.get(index, ())}
        for index, row in enumerate(raw) if isinstance(row, dict)
    ]


def text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def image_url(value):
    return web_url(value.get("mainUrl")) if isinstance(value, dict) else ""


def web_url(value):
    value = text(value, 500)
    if not value:
        return ""
    try:
        joined = urljoin(settings.SHIKIMORI_URL + "/", value)
        parts = urlsplit(joined)
    except ValueError:
        return ""
    return joined if parts.scheme in {"http", "https"} and parts.hostname and len(joined) <= 500 else ""


def positive_id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 < value < 2**63 else None


def episode_count(value):
    return value if type(value) is int and 0 <= value < 2**31 else None


def popularity(value):
    return sum(
        episode_count(entry.get("count")) or 0 for entry in value if isinstance(entry, dict)
    ) if isinstance(value, list) else 0


def incomplete_date(value):
    if not isinstance(value, dict):
        return ""
    year, month, day = (value.get(field) for field in ("year", "month", "day"))
    if type(year) is not int or not 1 <= year <= 9999:
        return ""
    if type(month) is not int or not 1 <= month <= 12:
        return f"{year:04}"
    if type(day) is int:
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            pass
    return f"{year:04}-{month:02}"


def episode_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_datetime(value)
        return parsed.astimezone(UTC) if parsed and timezone.is_aware(parsed) else None
    except (ValueError, OverflowError):
        return None


def rating(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number.quantize(Decimal("0.01")) if number.is_finite() and 0 < number <= 10 else None


def genres(value):
    if not isinstance(value, list):
        return []
    result = {}
    for genre in value:
        if not isinstance(genre, dict):
            continue
        identifier = positive_id(genre.get("id"))
        name = text(genre.get("russian") or genre.get("name"), 80)
        if identifier and name:
            result[identifier] = {"id": identifier, "name": name, "kind": text(genre.get("kind"), 32)}
    return list(result.values())


def relations(value):
    if not isinstance(value, list):
        return []
    result = {}
    for relation in value:
        target = relation.get("anime") if isinstance(relation, dict) else None
        if not isinstance(target, dict):
            continue
        identifier = positive_id(target.get("id"))
        name = text(target.get("russian") or target.get("name") or target.get("english"), 255)
        kind = text(relation.get("relationKind"), 40)
        if identifier and name and kind:
            status = target.get("status")
            result[(identifier, kind)] = {
                "related_id": identifier, "title": name, "kind": kind,
                "label": text(relation.get("relationText"), 80),
                "status": text(status, 32),
            }
    return list(result.values())


def metadata(row):
    fields = {
        key: text(row[key], 255) for key in ("name", "russian", "english", "japanese") if key in row
    }
    for key in ("kind", "status", "season"):
        if key in row:
            fields[key] = text(row[key], 32)
    for remote, local, normalize in (
        ("url", "source_url", web_url),
        ("poster", "poster_url", image_url),
        ("score", "score", rating),
        ("statusesStats", "popularity", popularity),
        ("episodes", "episodes", episode_count),
        ("episodesAired", "episodes_aired", episode_count),
        ("airedOn", "aired_on", incomplete_date),
        ("releasedOn", "released_on", incomplete_date),
        ("nextEpisodeAt", "next_episode_at", episode_time),
        ("genres", "genres", genres),
    ):
        if remote in row:
            fields[local] = normalize(row[remote])
    if isinstance(row.get("screenshots"), list):
        fields["banner_url"] = next((
            url for shot in row["screenshots"]
            if isinstance(shot, dict) and (url := web_url(shot.get("originalUrl")))
        ), "")
    if isinstance(row.get("studios"), list):
        fields["studios"] = list(dict.fromkeys(
            name for studio in row["studios"]
            if isinstance(studio, dict) and (name := text(studio.get("name"), 120))
        ))[:8]
    if "duration" in row:
        fields["duration"] = episode_count(row["duration"]) or None
    if "description" in row:
        fields["description"] = text(row["description"], 30000)
    if isinstance(row.get("synonyms"), list):
        fields["synonyms"] = list(dict.fromkeys(
            name for item in row["synonyms"] if (name := text(item, 255))
        ))[:16]
    return fields
