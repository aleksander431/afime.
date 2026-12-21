import json
import re
from base64 import b32decode
from concurrent.futures import ThreadPoolExecutor, wait
from hashlib import sha256
from http.client import HTTPException
from itertools import zip_longest
from pathlib import PurePosixPath
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from django.conf import settings
from django.core.cache import cache

from . import dubs, release_search, rutracker_details


class MediaServiceError(Exception):
    pass


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = build_opener(NoRedirects())
MAX_SEARCH_BYTES = 4 * 1024 * 1024
SEARCH_ERROR = "JacRed не выполнил запрос. Проверьте доступность сервиса и настройки Torznab."
KNABEN_ERROR = "Knaben не выполнил запрос."
TITLE_LOOKUP_ERROR = "Shikimori не выполнил запрос."
SEARCH_HEADERS = {"Accept": "application/json", "User-Agent": "afime/0.1"}
PREPARATION_ERROR = "TorrServer не смог подготовить раздачу. Попробуйте выбрать её снова."
TORZNAB_ATTR = "{http://torznab.com/schemas/2015/feed}attr"
VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".avi": "video/x-msvideo",
}


def get_json(request, message, timeout=20, *, max_bytes=None):
    try:
        with opener.open(request, timeout=timeout) as response:
            if max_bytes is not None:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise MediaServiceError(message)
                return json.loads(body)
            return json.load(response)
    except HTTPError as error:
        error.close()
        raise MediaServiceError(message) from error
    except (HTTPException, OSError, ValueError) as error:
        raise MediaServiceError(message) from error


def magnet_info_hash(link):
    if not isinstance(link, str) or not link.startswith("magnet:?"):
        return None
    topics = parse_qs(link.removeprefix("magnet:?")).get("xt", ())
    for topic in topics:
        match = re.fullmatch(r"urn:btih:([a-f0-9]{40}|[a-z2-7]{32})", topic, re.I | re.ASCII)
        if match:
            value = match[1]
            return b32decode(value.upper()).hex() if len(value) == 32 else value.lower()
    return None


def search_releases(query):
    params = urlencode({"t": "search", "q": query, "limit": 50})
    headers = {"Accept": "application/rss+xml"}
    if settings.JACRED_API_KEY:
        headers["X-Api-Key"] = settings.JACRED_API_KEY
    request = Request(f"{settings.JACRED_URL}/torznab/api?{params}", headers=headers)
    try:
        with opener.open(request, timeout=7) as response:
            body = response.read(MAX_SEARCH_BYTES + 1)
        if len(body) > MAX_SEARCH_BYTES:
            raise MediaServiceError(SEARCH_ERROR)
        root = ElementTree.fromstring(body)
    except HTTPError as error:
        error.close()
        if error.code in (401, 403):
            raise MediaServiceError("JacRed отклонил запрос. Проверьте ключ JACRED_API_KEY.") from error
        raise MediaServiceError(SEARCH_ERROR) from error
    except (HTTPException, OSError, ValueError, ElementTree.ParseError) as error:
        raise MediaServiceError(SEARCH_ERROR) from error
    if root.tag == "error" and root.get("code") in ("100", "101"):
        raise MediaServiceError("JacRed отклонил запрос. Проверьте ключ JACRED_API_KEY.")
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise MediaServiceError(SEARCH_ERROR)

    releases = []
    for item in channel.iterfind("item"):
        attrs = {attr.get("name"): attr.get("value") for attr in item.findall(TORZNAB_ATTR)}
        enclosure = item.find("enclosure")
        links = (attrs.get("magneturl"), item.findtext("link"), enclosure.get("url") if enclosure is not None else None)
        magnet = next((link for link in links if magnet_info_hash(link)), None)
        if magnet is None:
            continue
        seeders = attrs.get("seeders", "")
        description = item.find("description")
        description_html = ElementTree.tostring(description, encoding="unicode") if description is not None and len(description) else item.findtext("description", "")
        releases.append({
            "link": magnet,
            "title": item.findtext("title") or "Без названия",
            "indexer": item.findtext("jackettindexer") or attrs.get("tracker"),
            "seeders": int(seeders) if seeders and re.fullmatch(r"[0-9]{1,9}", seeders) else None,
            "description_dubs": dubs.description_studios((description_html or "")[:65536]),
            "rutracker_topic": rutracker_details.topic_id(item.findtext("comments")),
        })
        if len(releases) == 50:
            break
    return releases


def search_jacred_index(scope):
    bases = tuple(dict.fromkeys(release_search.base_title(title, scope.season) or title for title in scope.queries))
    russian = tuple(title for title in bases if release_search.CYRILLIC.search(title))
    queries = tuple(dict.fromkeys((*russian, *bases)))[:2]
    params = urlencode(dict(zip(("search", "altname"), queries)))
    headers = {"Accept": "application/json"}
    if settings.JACRED_API_KEY:
        headers["X-Api-Key"] = settings.JACRED_API_KEY
    request = Request(f"{settings.JACRED_URL}/api/v1.0/torrents?{params}", headers=headers)
    message = "Прямой поиск в индексе JacRed не удался."
    try:
        hits = get_json(request, message, timeout=7, max_bytes=MAX_SEARCH_BYTES)
    except MediaServiceError as error:
        cause = error.__cause__
        if isinstance(cause, HTTPError) and cause.code == 404:
            return None
        raise
    if not isinstance(hits, list):
        raise MediaServiceError(message)

    releases = []
    for hit in hits:
        if not isinstance(hit, dict) or not magnet_info_hash(hit.get("magnet")):
            continue
        title, tracker, seeders = hit.get("title"), hit.get("tracker"), hit.get("sid")
        if not isinstance(title, str) or not title or not isinstance(tracker, str) or not tracker:
            continue
        releases.append({
            "link": hit["magnet"], "title": title, "indexer": tracker,
            "seeders": seeders if type(seeders) is int and seeders >= 0 else None,
            "rutracker_topic": rutracker_details.topic_id(hit.get("url")),
        })
    return releases


def search_knaben(query):
    params = urlencode({"q": query, "s": 50})
    request = Request(f"{settings.KNABEN_SEARCH_URL}?{params}", headers=SEARCH_HEADERS)
    response = get_json(request, KNABEN_ERROR, timeout=7)
    hits = response.get("hits") if isinstance(response, dict) else None
    if not isinstance(hits, list):
        raise MediaServiceError(KNABEN_ERROR)
    releases = []
    for hit in hits:
        if not isinstance(hit, dict) or not magnet_info_hash(hit.get("magnetUrl")):
            continue
        tracker = hit.get("tracker")
        title = hit.get("title")
        seeders = hit.get("seeders")
        releases.append({
            "link": hit["magnetUrl"],
            "title": title if isinstance(title, str) and title else "Без названия",
            "indexer": tracker if isinstance(tracker, str) and tracker else "Knaben",
            "seeders": seeders if type(seeders) is int and seeders >= 0 else None,
            "description_dubs": dubs.description_studios(hit.get("description", "")[:65536])
            if isinstance(hit.get("description"), str) else [],
        })
    return releases


def lookup_original_title(query):
    params = urlencode({"search": query, "limit": 5})
    request = Request(f"{settings.SHIKIMORI_URL}/api/animes?{params}", headers=SEARCH_HEADERS)
    results = get_json(request, TITLE_LOOKUP_ERROR, timeout=3)
    if not isinstance(results, list):
        raise MediaServiceError(TITLE_LOOKUP_ERROR)
    for result in results:
        if not isinstance(result, dict):
            continue
        title, russian = result.get("name"), result.get("russian")
        if isinstance(russian, str) and russian.casefold() == query.casefold() and isinstance(title, str):
            if title and title.casefold() != query.casefold():
                return title
    return None


def find_releases(query):
    if not settings.KNABEN_SEARCH_URL:
        return sorted(search_releases(query), key=preferred_source), False

    errors = []
    batches = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        live = [pool.submit(search_knaben, query)]
        local = [pool.submit(search_releases, query)]
        if settings.SHIKIMORI_URL and re.search(r"[а-яё]", query, re.I):
            try:
                alias = lookup_original_title(query)
            except MediaServiceError as error:
                errors.append(error)
            else:
                if alias:
                    live.append(pool.submit(search_knaben, alias))
                    local.append(pool.submit(search_releases, alias))

        for search in live + local:
            try:
                batches.append(search.result())
            except MediaServiceError as error:
                errors.append(error)

    if not batches:
        raise MediaServiceError("Поиск временно недоступен. " + " ".join(dict.fromkeys(map(str, errors))))
    return merge_releases(batches), bool(errors)


def preferred_source(release):
    return release_search.tracker_priority(release.get("indexer"))


def catalog_release_rank(release, episode, preferred_dub):
    season = {"matched": 0, "unknown": 1, "other": 2}.get(release.get("season_match"), 0)
    title = release["title"]
    return (
        season, release_search.episode_rank(title, episode), preferred_source(release),
        not (preferred_dub and preferred_dub in dubs.release_studios(
            release, extra=rutracker_details.cached_dubs(release.get("rutracker_topic")) or (),
        )), -(release.get("seeders") or 0),
    )


def merge_releases(batches, rank=preferred_source):
    unique = {}
    for ranked_results in zip_longest(*batches):
        for release in ranked_results:
            if release is None:
                continue
            identifier = magnet_info_hash(release["link"])
            previous = unique.get(identifier)
            if previous is None:
                unique[identifier] = release
                continue
            chosen = release if rank(release) < rank(previous) else previous
            topic = chosen.get("rutracker_topic") or previous.get("rutracker_topic") or release.get("rutracker_topic")
            unique[identifier] = {
                **chosen,
                "description_dubs": list(dict.fromkeys([
                    *previous.get("description_dubs", ()), *release.get("description_dubs", ()),
                ])),
                "rutracker_topic": topic,
            }
    return sorted(unique.values(), key=rank)[:50]


def catalog_batches(scope, *, refresh=False):
    searchers = []
    if settings.JACRED_URL:
        searchers.append(search_releases)
    if settings.KNABEN_SEARCH_URL:
        searchers.append(search_knaben)
    if not searchers:
        raise MediaServiceError("Источники поиска ещё не настроены.")

    fingerprint = json.dumps([
        scope.queries, settings.JACRED_URL, settings.JACRED_API_KEY, settings.KNABEN_SEARCH_URL,
    ])
    key = "catalog-release-batches:" + sha256(fingerprint.encode()).hexdigest()
    cached = None if refresh else cache.get(key)
    if cached is not None:
        return cached

    pool = ThreadPoolExecutor(max_workers=8)
    try:
        futures = [pool.submit(search_jacred_index, scope)] if settings.JACRED_URL and scope.queries else []
        futures.extend(
            pool.submit(search, title) for title in scope.queries for search in searchers
        )
        done, pending = wait(futures, timeout=9)
        batches, errors = [], []
        for future in futures:
            if future in done:
                try:
                    batch = future.result()
                    if batch is not None:
                        batches.append(batch)
                except MediaServiceError as error:
                    errors.append(str(error))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if not batches:
        reasons = " ".join(dict.fromkeys(errors))
        raise MediaServiceError(f"Поиск временно недоступен. {reasons}".strip())
    result = batches, bool(pending or errors)
    cache.set(key, result, timeout=15 if result[1] else 120)
    return result


def find_catalog_releases(titles, *, episode=None, preferred_dub=None, refresh=False):
    scope = release_search.CatalogSearch.from_titles(" ".join(title.split()) for title in titles if title.strip())
    batches, partial = catalog_batches(scope, refresh=refresh)
    candidates = []
    for batch in batches:
        matching = []
        for release in batch:
            title = release["title"]
            if not scope.matches(title):
                continue
            season = scope.season_rank(title)
            matching.append({
                **release,
                "season_match": ("matched" if season == 0 else "unknown" if season == 1 else "other")
                if scope.season is not None else "",
            })
        candidates.append(matching)
    return merge_releases(candidates, rank=lambda release: catalog_release_rank(release, episode, preferred_dub)), partial


def torrent_metrics():
    rows = get_json(Request(
        settings.TORRSERVER_URL + "/torrents", data=b'{"action":"list"}',
        headers={"Content-Type": "application/json"},
    ), PREPARATION_ERROR, timeout=3, max_bytes=4 * 1024 * 1024)
    if not isinstance(rows, list):
        raise MediaServiceError(PREPARATION_ERROR)
    speed = peers = 0
    for item in rows:
        if not isinstance(item, dict):
            raise MediaServiceError(PREPARATION_ERROR)
        # TorrServer omits fields with zero values.
        rate, active = item.get("download_speed", 0), item.get("active_peers", 0)
        if type(rate) not in (int, float) or not 0 <= rate < 10**15 or type(active) is not int or active < 0:
            raise MediaServiceError(PREPARATION_ERROR)
        speed += rate
        peers += active
    return {"speed": int(speed), "peers": peers}


def torrent_request(**payload):
    response = get_json(
        Request(
            settings.TORRSERVER_URL + "/torrents",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        ),
        PREPARATION_ERROR,
        timeout=5,
    )
    if not isinstance(response, dict):
        raise MediaServiceError("TorrServer вернул неожиданный ответ.")
    return response


def add_release(release):
    if not magnet_info_hash(release["link"]):
        raise MediaServiceError("Раздача устарела. Повторите поиск в JacRed.")
    status = torrent_request(action="add", link=release["link"], title=release["title"])
    info_hash = status.get("hash")
    if not isinstance(info_hash, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", info_hash):
        raise MediaServiceError("TorrServer не вернул хеш раздачи.")
    return info_hash


def probe_mkv(info_hash, index):
    url = f"{settings.TORRSERVER_URL}/gst/{info_hash}/probe?{urlencode({'index': index})}"
    return get_json(Request(url), "Не удалось прочитать дорожки MKV.", timeout=35)


def open_mkv_hls(identifier, asset, params, *, external_audio=False):
    url = f"{settings.TORRSERVER_URL}/gst/{identifier}/{asset}?{urlencode(params)}"
    timeout = 20
    if asset == "master.m3u8":
        timeout = 85 if external_audio else 35
    elif asset == "init.mp4" or asset.startswith("seg/"):
        timeout = 65 if external_audio else 30
    try:
        return opener.open(Request(url), timeout=timeout)
    except HTTPError as error:
        error.close()
        raise MediaServiceError("Не удалось открыть HLS-поток MKV.") from error
    except (HTTPException, OSError) as error:
        raise MediaServiceError("TorrServer не ответил на запрос HLS.") from error


def indexed_files(file_stats, content_types):
    files = {}
    for file in file_stats:
        name, index = file.get("path"), file.get("id")
        if not isinstance(name, str) or type(index) is not int or index < 0:
            continue
        path = PurePosixPath(name)
        if content_type := content_types.get(path.suffix.lower()):
            files[str(index)] = {"path": str(path), "name": path.name, "type": content_type}
    return files


def video_files(file_stats):
    return indexed_files(file_stats, VIDEO_TYPES)


def mka_files(file_stats):
    files = indexed_files(file_stats, {".mka": "audio/x-matroska"})
    return {index: file for index, file in files.items() if int(index) > 0}


def open_stream(info_hash, index, name, method, headers):
    params = urlencode({"link": info_hash, "index": index, "play": ""})
    filename = quote(name, safe="")
    request = Request(
        f"{settings.TORRSERVER_URL}/stream/{filename}?{params}",
        headers=headers,
        method=method,
    )
    try:
        return opener.open(request, timeout=30)
    except HTTPError as error:
        if error.code == 416:
            return error
        error.close()
        raise MediaServiceError("TorrServer не смог открыть видео.") from error
    except (HTTPException, OSError) as error:
        raise MediaServiceError("TorrServer не ответил вовремя или недоступен.") from error
