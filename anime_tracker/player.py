from concurrent.futures import ThreadPoolExecutor
from time import time
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST, require_safe

from . import (
    dubs, episodes, magnet_playback, media_services, mkv_player, playback,
    player_context, preferences, release_search, rutracker_details, rutracker_search, source_choice,
)
from .media_services import MediaServiceError
from .models import Anime, ProgressState
from .room_access import guest_media, protect_stream
from .shikimori import positive_id


MAX_MAGNET_LENGTH = 8192
STREAM_TOKEN_AGE = 12 * 60 * 60


def stream_salt(request):
    return f"player-stream:{request.session.session_key}"


def stream_token(request, info_hash, index, name, content_type):
    return signing.dumps([info_hash, index, name, content_type], salt=stream_salt(request))


def load_stream_token(request, token):
    try:
        return signing.loads(token, salt=stream_salt(request), max_age=STREAM_TOKEN_AGE)
    except signing.BadSignature as error:
        raise Http404 from error


def manual_release(link):
    link = link.strip()
    info_hash = media_services.magnet_info_hash(link) if len(link) <= MAX_MAGNET_LENGTH else None
    if not info_hash:
        return None
    # Ignore URLs from manual input so only the configured torrent service chooses peer sources.
    return {"link": f"magnet:?xt=urn:btih:{info_hash}", "title": "Раздача по magnet-ссылке"}


def preferred_dub(user, anime_id):
    return ProgressState.objects.filter(user=user, anime_id=anime_id).values_list("preferred_dub", flat=True).first()


def release_details(release):
    identifier = release.get("rutracker_topic")
    studios = rutracker_details.cached_dubs(identifier)
    keys = dubs.studio_keys(release.get("dubs", ()), studios or ())
    return {
        **release, "dubs": keys, "dub_names": [dubs.STUDIOS[key][0] for key in keys],
        "details_pending": bool(identifier and studios is None),
    }


def saved_releases(request, anime_id):
    saved = request.player_data.get("releases", {})
    if (saved.get("viewing") or {}).get("id") == anime_id and saved.get("expires", 0) >= time():
        return saved.get("results", {})
    return {}


def indexed_episodes(anime, releases):
    if anime.status != Anime.Status.ONGOING or anime.kind == Anime.Kind.MOVIE:
        return set()
    confirmed = episodes.confirmed_episodes(anime)
    maximum = episodes.total_episodes(anime) or episodes.MAX_EPISODE
    indexed = set()
    for release in releases:
        if release.get("season_match", "") not in {"", "matched"}:
            continue
        for first, last in release_search.episode_ranges(release["title"]):
            if first > 0:
                indexed.update(range(max(confirmed + 1, first), min(last, maximum) + 1))
    return indexed


def page(request, status=200, **context):
    viewing = context.get("viewing")
    if viewing:
        anime = context.get("anime") or Anime.objects.filter(pk=viewing["id"]).first()
        context["anime"] = anime

    if viewing and request.user.is_authenticated and "preferred_dub" not in context:
        prefs = preferences.current(request.user)
        context["preferred_dub"] = preferred_dub(request.user, viewing["id"]) or prefs.studio or prefs.last_studio

    saved = request.player_data.get("releases", {})
    source_view = saved.get("viewing")
    matching_search = viewing and source_view and viewing["id"] == source_view["id"]
    if viewing and "releases" not in context:
        context["releases"] = dict(sorted(
            saved_releases(request, viewing["id"]).items(),
            key=lambda item: media_services.catalog_release_rank(item[1], viewing["episode"], context.get("preferred_dub")),
        ))
    releases = {identifier: release_details(release) for identifier, release in context.get("releases", {}).items()}
    for release in releases.values():
        if viewing and release_search.episode_rank(release["title"], viewing["episode"]) == 2:
            release["episode_match"] = "other"
    if viewing and anime and request.user.is_authenticated and anime.kind != Anime.Kind.MOVIE:
        current = viewing["episode"] or 0
        confirmed = episodes.confirmed_episodes(anime)
        indexed = indexed_episodes(anime, releases.values())
        baseline = confirmed or current
        available = sorted(set(range(1, baseline + 1)) | indexed | ({current} if current else set()))
        start = (max(current, 1) - 1) // 24 * 24 + 1
        marks = episodes.marks_for(request.user, anime).watched
        context["episode_strip"] = [
            (number, number in marks, number in indexed) for number in available if start <= number < start + 24
        ]
        context["earlier_episode"] = next((number for number in reversed(available) if number < start), None)
        context["later_episode"] = next((number for number in available if number >= start + 24), None)
    context["releases"] = releases
    context["release_details_pending"] = any(release["details_pending"] for release in releases.values())
    choices = {key for release in releases.values() for key in release.get("dubs", ())}
    context["dub_choices"] = [(key, value[0]) for key, value in dubs.STUDIOS.items() if key in choices]
    context["dub_filter"] = saved.get("dub_filter", "") if matching_search or not viewing else ""
    torrent = request.player_data.get("torrent", {})
    if request.resolver_match.url_name == "player-files" and torrent.get("alternatives") and context.get("error"):
        context["failed_source"] = torrent["release_id"]
    context["scope"] = "?ctx=" + request.player_key if request.player_key else ""
    return render(request, "player.html", context, status=status)


def episode_search(anime_id, number):
    return redirect(reverse("anime-watch", args=[anime_id]) + f"?episode={number}")


def sorted_files(torrent):
    return dict(sorted(torrent["files"].items(), key=lambda item: playback.file_order(item[1]["path"])))


def search_results(request, releases, partial, **context):
    anime = context.get("anime")
    aliases = (anime.title, *anime.other_titles) if anime else ()
    results = {uuid4().hex: dubs.describe(release, aliases) for release in releases}
    previous = request.player_data.get("releases", {})
    viewing = context.get("viewing")
    query = context.get("query")
    same_search = (
        (previous.get("viewing") or {}).get("id") == (viewing or {}).get("id")
        and previous.get("query") == query
    )
    if not request.player_key:
        player_context.start(request)
    results = {request.player_key + key: item for key, item in results.items()}
    player_context.save(request, "releases", {
        "results": results, "expires": time() + (7200 if anime else 600), "viewing": viewing, "query": query,
        "dub_filter": previous.get("dub_filter", "") if same_search else "",
    })
    if request.session.get("torrent") and not request.GET.get("ctx"):
        request.session["releases"] = request.player_data["releases"]
    if request.method == "POST" and viewing and viewing["episode"]:
        choices = source_choice.candidates(
            request.user, viewing, {key: release_details(item) for key, item in results.items()},
            preferences.current(request.user), context["preferred_dub"],
        )
        if choices:
            return automatic_source(request, choices)
        context["error"] = "Нет точного совпадения с настройками. Выберите источник вручную."
    return page(request, releases=results, searched=True, partial=partial, **context)


def automatic_source(request, choices):
    search = request.player_data["releases"]
    viewing = search["viewing"]
    studio = preferred_dub(request.user, viewing["id"]) or preferences.current(request.user).studio
    for index, key in enumerate(choices):
        release = search["results"][key]
        try:
            info_hash = media_services.add_release(release)
        except MediaServiceError:
            continue
        player_context.save(request, "torrent", {
            "hash": info_hash.lower(), "link": release["link"], "title": release["title"],
            "release_id": key, "viewing": viewing, "use_saved_file": True,
            "dub": studio,
            "deadline": time() + 20, "automatic": True, "auto_episode": viewing["episode"], "alternatives": choices[index + 1:],
        })
        return redirect("player-files")
    player_context.save(request, "torrent", {})
    return page(request, viewing=viewing, error="Запуск не удался. Выберите другую раздачу.")


@never_cache
@login_required
@require_POST
@player_context.scoped
def retry_source(request):
    torrent = request.player_data.get("torrent", {})
    if not torrent.get("alternatives") or request.POST.get("failed") != torrent.get("release_id"):
        raise Http404
    return automatic_source(request, torrent["alternatives"])


@never_cache
@login_required
@require_GET
@player_context.scoped
def search(request):
    if request.GET.get("source") == "rutracker":
        query = request.GET.get("q", "").strip()
        context = {"direct": True, "query": query}
        if not query:
            return page(request, **context)
        if len(query) > 200:
            return page(request, status=400, error="Введите до 200 символов.", **context)
        try:
            rows = rutracker_search.search(query)
        except MediaServiceError as error:
            return page(request, error=str(error), tracker_url=rutracker_search.search_url(query), **context)
        return search_results(request, rows, False, **context)
    query = request.GET.get("q", "").strip()
    if not query:
        return page(request)
    if len(query) > 200:
        return page(request, status=400, error="Введите название длиной до 200 символов.")
    try:
        releases, partial = media_services.find_releases(query)
    except MediaServiceError as error:
        return page(request, query=query, error=str(error))
    return search_results(request, releases, partial, query=query)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@player_context.scoped
def magnet(request):
    form_context = {"magnet_mode": True, "magnet_max_length": MAX_MAGNET_LENGTH}
    saved = magnet_playback.last_file(request.user)
    if saved:
        form_context.update(
            magnet_link=f"magnet:?xt=urn:btih:{saved.info_hash}", magnet_file=saved.file_name,
            magnet_position=playback.format_position(saved.position_seconds) if saved.position_seconds else "",
        )
    if request.method != "POST":
        return page(request, **form_context)

    if settings.LITE and "resume" in request.POST:
        from .models import LitePlayback
        saved = get_object_or_404(LitePlayback, user=request.user, pk=positive_id(request.POST["resume"]))
        release = manual_release(f"magnet:?xt=urn:btih:{saved.info_hash}")
    else:
        release = manual_release(request.POST.get("magnet", ""))
    if not release:
        return page(
            request, status=400, error="Вставьте magnet-ссылку с хешем BitTorrent (btih).", **form_context,
        )

    try:
        added_hash = media_services.add_release(release)
    except MediaServiceError as error:
        return page(request, status=502, error=str(error), **form_context)

    info_hash = added_hash.lower()
    torrent = {
        "hash": info_hash, "title": release["title"], "deadline": time() + 45, "magnet_mode": True,
    }
    if saved and saved.info_hash == info_hash:
        torrent["magnet_resume_index"] = saved.file_index
    player_context.save(request, "torrent", torrent)
    return redirect("player-files")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@player_context.scoped
def catalog_search(request, anime_id):
    if not positive_id(anime_id):
        raise Http404
    anime = get_object_or_404(Anime, pk=anime_id)
    raw_episode = request.GET.get("episode")
    episode = positive_id(raw_episode)
    if raw_episode and (not episode or episode > episodes.MAX_EPISODE):
        raise Http404
    viewing = {"id": anime.pk, "title": anime.title, "episode": episode}
    studio = preferred_dub(request.user, anime.pk) or preferences.current(request.user).studio or None
    try:
        releases, partial = media_services.find_catalog_releases(
            (anime.title, *anime.other_titles), episode=episode, preferred_dub=studio,
            refresh=request.GET.get("refresh") == "1",
        )
    except MediaServiceError as error:
        return page(request, viewing=viewing, error=str(error))
    return search_results(request, releases, partial, viewing=viewing, anime=anime, preferred_dub=studio)


@never_cache
@login_required
@require_POST
@player_context.scoped
def release_dubs(request):
    requested = request.POST.getlist("release")
    if not 1 <= len(requested) <= rutracker_details.MAX_TOPICS_PER_REQUEST:
        return HttpResponseBadRequest()
    stored = request.player_data.get("releases", {})
    if stored.get("expires", 0) < time() or (stored.get("viewing") and not request.user.is_authenticated):
        raise Http404
    selected = {}
    for key in requested:
        release = stored.get("results", {}).get(key)
        if not release or not release.get("rutracker_topic"):
            raise Http404
        selected[key] = release

    topics = list(dict.fromkeys(release["rutracker_topic"] for release in selected.values()))
    with ThreadPoolExecutor(max_workers=rutracker_details.MAX_TOPICS_PER_REQUEST) as pool:
        fetched = dict(zip(topics, pool.map(lambda topic: rutracker_details.fetch_dubs(topic, media_services.opener), topics)))
    result = {}
    for key, release in selected.items():
        studios = fetched[release["rutracker_topic"]]
        result[key] = {
            "available": isinstance(studios, list),
            "studios": [{"key": studio, "label": dubs.STUDIOS[studio][0]}
                        for studio in dubs.studio_keys(release.get("dubs", ()), studios or ())],
        }
    return JsonResponse({"releases": result})


@never_cache
@login_required
@require_POST
@player_context.scoped
def select(request):
    results = request.player_data.get("releases", {})
    viewing = results.get("viewing")
    release = results.get("results", {}).get(request.POST.get("release"))
    if not release or results["expires"] < time():
        return page(request, status=400, viewing=viewing, error="Выдача устарела. Повторите поиск.")
    if viewing:
        number = request.POST.get("episode")
        if number:
            number = positive_id(number)
            if not number or number > episodes.MAX_EPISODE:
                raise Http404
            viewing = {**viewing, "episode": number}
    studio_keys = release_details(release)["dubs"]
    selected_filter = request.POST.get("dub", "")
    dub = selected_filter if selected_filter in studio_keys else ""
    player_context.save(request, "releases", {**results, "dub_filter": dub})
    if not dub and len(studio_keys) == 1:
        dub = studio_keys[0]
    if dub not in studio_keys:
        dub = ""
    current = request.player_data.get("torrent", {})
    current_file = request.POST.get("current_file")
    previous = current.get("previous")
    if current_file and current_file in current.get("files", {}):
        previous = {
            "torrent": {key: value for key, value in current.items() if key != "previous"},
            "index": current_file,
        }
    try:
        if release.get("direct_topic"):
            release = rutracker_search.resolve(release)
        info_hash = media_services.add_release(release)
    except MediaServiceError as error:
        return page(
            request, status=502, viewing=viewing, error=str(error),
            direct=bool(release.get("direct_topic")), query=results.get("query"),
            return_to_file=current_file if current_file in current.get("files", {}) else None,
            return_to_previous=bool(current.get("previous")),
        )
    if viewing and request.user.is_authenticated and dub:
        preferences.remember_studio(request.user, dub)
    torrent = {
        "hash": info_hash.lower(),
        "link": release["link"],
        "title": release["title"],
        "release_id": request.POST.get("release"),
        "dub": dub,
        "match_episode": release.get("season_match") != "other"
        and (not viewing or release_search.episode_rank(release["title"], viewing["episode"]) != 2),
        "deadline": time() + 45,
        "viewing": viewing,
        "use_saved_file": bool(viewing and viewing["episode"] and request.user.is_authenticated),
    }
    if settings.LITE:
        torrent["magnet_mode"] = True
    if previous:
        torrent["previous"] = previous
    player_context.save(request, "torrent", torrent)
    return redirect("player-files")


@never_cache
@login_required
@require_GET
@player_context.scoped
def files(request):
    torrent = request.player_data.get("torrent")
    if not torrent:
        return redirect("player")
    viewing = torrent.get("viewing")
    resume_index = torrent.get("resume_index")
    fallback = {"return_to_previous": bool(torrent.get("previous")), "magnet_mode": torrent.get("magnet_mode", False)}
    if "files" not in torrent:
        try:
            status = media_services.torrent_request(action="get", hash=torrent["hash"])
        except MediaServiceError as error:
            if resume_index is not None:
                return episode_search(viewing["id"], viewing["episode"])
            return page(request, status=502, viewing=viewing, error=str(error), **fallback)
        file_stats = status.get("file_stats")
        if request.headers.get("X-Afime-Poll") == "1":
            return HttpResponse(status=204 if file_stats or time() >= torrent["deadline"] else 202)
        if not file_stats:
            if time() < torrent["deadline"]:
                return page(request, viewing=viewing, title=torrent["title"], pending=True, **fallback)
            if resume_index is not None:
                return episode_search(viewing["id"], viewing["episode"])
            return page(
                request, viewing=viewing, **fallback,
                error="TorrServer не получил список файлов. Попробуйте другую раздачу.",
            )
        torrent["files"] = media_services.video_files(file_stats)
        torrent["audio_files"] = media_services.mka_files(file_stats)
        player_context.save(request, "torrent", torrent)
    if resume_index is not None:
        del torrent["resume_index"]
        player_context.save(request, "torrent", torrent)
        if str(resume_index) in torrent["files"]:
            return redirect("player-watch", index=resume_index)
        return episode_search(viewing["id"], viewing["episode"])
    if not torrent["files"]:
        return page(request, viewing=viewing, error="В раздаче нет видеофайлов поддерживаемых типов.", **fallback)
    if "magnet_resume_index" in torrent:
        index = torrent.pop("magnet_resume_index")
        player_context.save(request, "torrent", torrent)
        if str(index) in torrent["files"]:
            return redirect("player-watch", index=index)
    if torrent.get("magnet_mode") and len(torrent["files"]) == 1:
        return redirect("player-watch", index=next(iter(torrent["files"])))
    if torrent.pop("use_saved_file", False) and request.user.is_authenticated:
        player_context.save(request, "torrent", torrent)
        saved = playback.saved_file(request.user, viewing["id"], torrent, viewing["episode"])
        if saved is None and torrent.get("match_episode", True):
            anime = get_object_or_404(Anime, pk=viewing["id"])
            saved, _ = playback.matching_file(
                torrent["files"], viewing["episode"], torrent["title"], episodes.total_episodes(anime),
            )
        if saved is None and torrent.get("automatic") and len(torrent["files"]) == 1:
            anime = get_object_or_404(Anime, pk=viewing["id"])
            if anime.kind == Anime.Kind.MOVIE:
                saved = next(iter(torrent["files"]))
        if saved is not None:
            return redirect("player-watch", index=saved)
    return page(request, viewing=viewing, title=torrent["title"], files=sorted_files(torrent), **fallback)


@never_cache
@login_required
@require_POST
@player_context.scoped
def restore_source(request):
    previous = request.player_data.get("torrent", {}).get("previous")
    if not previous:
        raise Http404
    player_context.save(request, "torrent", previous["torrent"])
    return redirect("player-watch", index=int(previous["index"]))


@never_cache
@login_required
@require_GET
@player_context.scoped
def watch(request, index):
    torrent = request.player_data.get("torrent", {})
    file = torrent.get("files", {}).get(str(index))
    if file is None:
        raise Http404
    token = stream_token(request, torrent["hash"], index, file["name"], file["type"])
    mkv = None
    if file["type"] == "video/x-matroska":
        if "audio_files" not in torrent:
            try:
                status = media_services.torrent_request(action="get", hash=torrent["hash"])
            except MediaServiceError:
                status = {}
            if status.get("file_stats"):
                torrent["audio_files"] = media_services.mka_files(status["file_stats"])
                player_context.save(request, "torrent", torrent)
        mkv = mkv_player.media_token(request, torrent["hash"], index, playback.external_audio(torrent, index))
    viewing = torrent.get("viewing")
    context = {}
    if torrent.get("magnet_mode"):
        if not request.user.is_authenticated:
            raise Http404
        context = magnet_playback.open_file(request, torrent, index)
    elif viewing and request.user.is_authenticated:
        anime = get_object_or_404(Anime, pk=viewing["id"])
        limit = episodes.total_episodes(anime) or episodes.MAX_EPISODE
        label = playback.episode_label(file["name"])
        number = viewing["episode"] or (1 if limit == 1 else label[1] if label else None)
        if number and 1 <= number <= limit:
            indexed = indexed_episodes(anime, saved_releases(request, anime.pk).values())
            context = playback.open_episode(request, anime, number, torrent, index, indexed=indexed)
            viewing = {**viewing, "episode": number}
            if torrent.pop("dub", None):
                player_context.save(request, "torrent", torrent)
        else:
            context["episode_max"] = limit
    return page(
        request, viewing=viewing, title=file["name"], token=token, mkv=mkv, index=index,
        auto_launch=bool(viewing and viewing.get("episode") and viewing["episode"] == torrent.get("auto_episode")),
        alternate_key=torrent.get("release_id") if torrent.get("alternatives") else None,
        track_scope=f'{request.user.pk}:{torrent["hash"]}',
        files=sorted_files(torrent) if len(torrent["files"]) > 1 else {}, current_file=str(index),
        current_release=torrent.get("release_id"), return_to_previous=bool(torrent.get("previous")),
        magnet_mode=torrent.get("magnet_mode", False), **context,
    )


@never_cache
@login_required
@require_POST
@player_context.scoped
def change_file(request):
    mapping, _, _, _ = playback.load_mapping(request, request.POST.get("token", ""))
    torrent = request.player_data.get("torrent", {})
    index = request.POST.get("file", "")
    if torrent.get("hash") != mapping.info_hash or index not in torrent.get("files", {}):
        raise Http404
    anime = mapping.state.anime
    torrent["viewing"] = {"id": anime.pk, "title": anime.title, "episode": mapping.number}
    player_context.save(request, "torrent", torrent)
    return redirect("player-watch", index=index)


@never_cache
@login_required
@require_POST
@player_context.scoped
def bind(request, index):
    torrent = request.player_data.get("torrent", {})
    viewing = torrent.get("viewing")
    if not viewing or str(index) not in torrent.get("files", {}):
        raise Http404
    anime = get_object_or_404(Anime, pk=viewing["id"])
    number = positive_id(request.POST.get("number"))
    if not number or number > (episodes.total_episodes(anime) or episodes.MAX_EPISODE):
        raise Http404
    torrent["viewing"] = {**viewing, "episode": number}
    player_context.save(request, "torrent", torrent)
    return redirect("player-watch", index=index)


@never_cache
@login_required
@require_POST
@player_context.scoped
def next_episode(request):
    mapping, _, _, current_index = playback.load_mapping(request, request.POST.get("token", ""))
    anime = mapping.state.anime
    indexed = indexed_episodes(anime, saved_releases(request, anime.pk).values())
    number = playback.next_number(request.user, anime, mapping.number, indexed=indexed)
    if number is None:
        return redirect("anime-detail", anime_id=anime.pk)
    return open_in_torrent(request, mapping, current_index, number)


@never_cache
@login_required
@require_POST
@player_context.scoped
def choose_episode(request):
    mapping, _, _, current_index = playback.load_mapping(request, request.POST.get("token", ""))
    number = positive_id(request.POST.get("episode"))
    anime = mapping.state.anime
    limit = max(episodes.confirmed_episodes(anime), mapping.number)
    indexed = indexed_episodes(anime, saved_releases(request, anime.pk).values())
    if not number or (number > limit and number not in indexed):
        raise Http404
    if number == mapping.number:
        torrent = request.player_data.get("torrent", {})
        if torrent.get("hash") == mapping.info_hash and str(current_index) in torrent.get("files", {}):
            return redirect("player-watch", index=current_index)
        return episode_search(mapping.state.anime_id, number)
    return open_in_torrent(request, mapping, current_index, number)


def open_in_torrent(request, mapping, current_index, number):
    anime = mapping.state.anime
    torrent = request.player_data.get("torrent", {})
    if torrent.get("hash") != mapping.info_hash or not torrent.get("files"):
        return episode_search(anime.pk, number)
    index, needs_choice = playback.next_file(request.user, anime, torrent, current_index, number)
    if index is None and not needs_choice:
        return episode_search(anime.pk, number)
    torrent["viewing"] = {"id": anime.pk, "title": anime.title, "episode": number}
    player_context.save(request, "torrent", torrent)
    if index is not None:
        return redirect("player-watch", index=index)
    return redirect("player-files")


@never_cache
@login_required
@require_POST
@player_context.scoped
def resume(request, record_id):
    record = get_object_or_404(
        playback.resumable(request.user).select_related("state__anime", "last_file"), pk=record_id,
    )
    anime, mapping = record.state.anime, record.last_file
    index = record.last_file_index
    try:
        status = media_services.torrent_request(action="get", hash=mapping.info_hash)
    except MediaServiceError:
        status = {}
    video_files = media_services.video_files(status.get("file_stats") or [])
    if video_files and str(index) not in video_files:
        return episode_search(anime.pk, record.number)
    if status.get("file_stats") and not video_files:
        return episode_search(anime.pk, record.number)
    if not video_files and not status.get("hash"):
        try:
            info_hash = media_services.add_release({"link": mapping.magnet, "title": mapping.release_title})
        except MediaServiceError:
            return episode_search(anime.pk, record.number)
        if info_hash.lower() != mapping.info_hash:
            return episode_search(anime.pk, record.number)
    torrent = {
        "hash": mapping.info_hash,
        "link": mapping.magnet,
        "title": mapping.release_title,
        "deadline": time() + 45,
        "viewing": {"id": anime.pk, "title": anime.title, "episode": record.number},
    }
    if video_files:
        torrent["files"] = video_files
        torrent["audio_files"] = media_services.mka_files(status["file_stats"])
    else:
        torrent["resume_index"] = index
    player_context.save(request, "torrent", torrent)
    if video_files:
        return redirect("player-watch", index=index)
    return redirect("player-files")


@never_cache
@require_safe
def stream(request, token):
    if token.startswith("guest."):
        room, _ = guest_media(request, token, "stream")
        info_hash, index, name, content_type = room.info_hash, room.file_index, room.file_name, room.content_type
    else:
        if not request.user.is_authenticated and not request.session.get("torrent"):
            raise Http404
        info_hash, index, name, content_type = load_stream_token(request, token)

    return serve_stream(request, info_hash, index, name, content_type)


def serve_stream(request, info_hash, index, name, content_type):
    headers = {header: request.headers[header] for header in ("Range", "If-Range") if header in request.headers}
    try:
        upstream = media_services.open_stream(info_hash, index, name, request.method, headers)
    except MediaServiceError as error:
        return HttpResponse(str(error), status=502, content_type="text/plain; charset=utf-8")

    status = upstream.getcode()
    if status not in (200, 206, 416):
        upstream.close()
        return HttpResponse(status=502)
    forwarded = {
        header: upstream.headers[header]
        for header in ("Accept-Ranges", "Content-Range", "Content-Length", "ETag", "Last-Modified")
        if header in upstream.headers
    }
    if request.method == "HEAD" or status == 416:
        upstream.close()
        if request.method != "HEAD":
            forwarded.pop("Content-Length", None)
        return HttpResponse(status=status, headers=forwarded, content_type=content_type)
    forwarded["X-Accel-Buffering"] = "no"
    response = FileResponse(upstream, status=status, headers=forwarded, content_type=content_type)
    return protect_stream(request, response)
