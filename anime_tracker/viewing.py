"""Short-lived player presence and optional opening markers."""
import json
from threading import Lock
from time import monotonic
from urllib.request import urlopen
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import monitoring, playback, player, shikimori

_lock = Lock()
_live = {}


def active():
    now = monotonic()
    with _lock:
        for key, (stamp, _) in list(_live.items()):
            if now - stamp > 45:
                del _live[key]
        return [row for _, row in _live.values()]


@login_required
@require_POST
def heartbeat(request):
    data = request.POST
    try:
        key = (request.user.pk, UUID(data.get("id", "")))
        position = int(data.get("position", "0"))
    except ValueError:
        return HttpResponseBadRequest()
    if not 0 <= position <= 86400:
        return HttpResponseBadRequest()
    if data.get("stop"):
        with _lock:
            _live.pop(key, None)
        return HttpResponse(status=204)
    if data.get("episode"):
        mapping, *_ = playback.load_mapping(request, data["episode"])
        title = f"{mapping.state.anime.title} · Серия {mapping.number}"
    else:
        player.load_stream_token(request, data.get("token", ""))
        title = "Совместный просмотр" if data.get("room") else "Видео по magnet-ссылке"
    if data.get("issue") in ("network", "decode", "format"):
        monitoring.record(data["issue"])
        return HttpResponse(status=204)
    diagnostics = {}
    if not data.get("cast"):
        for name, limit in (("buffer", 86400), ("stalls", 100000), ("height", 16384)):
            value = data.get(name, "")
            if value.isascii() and value.isdigit() and len(value) <= 6 and int(value) <= limit:
                diagnostics[name] = int(value)
    row = dict(**diagnostics, user=request.user.get_username(), title=title, position=position,
               cast=bool(data.get("cast")), quality=data.get("quality", "")[:6])
    active()
    with _lock:
        if len(_live) >= 256 and key not in _live:
            _live.pop(next(iter(_live)))
        _live[key] = (monotonic(), row)
    return HttpResponse(status=204)


def lookup(anime, number, duration):
    key = f"mal-id:{anime}"
    mal = cache.get(key)
    if mal is None:
        data, _ = shikimori.query(
            "query($ids: String!) { animes(ids: $ids, limit: 1) { id malId } }", {"ids": str(anime)}
        )
        item = data["animes"][0]
        if int(item["id"]) != anime:
            return {}
        mal = int(item["malId"])
        cache.set(key, mal, 86400)
    url = f"https://api.aniskip.com/v2/skip-times/{mal}/{number}?types=op&episodeLength={duration}"
    with urlopen(url, timeout=3) as response:
        entries = json.loads(response.read(65536))["results"]
    for entry in entries:
        if entry.get("skipType") != "op":
            continue
        interval = entry["interval"]
        start, end = float(interval["startTime"]), float(interval["endTime"])
        if 0 <= start < end < duration and 5 <= end - start <= 240:
            return {"start": start, "end": end}
    return {}


@never_cache
@login_required
@require_POST
def opening(request):
    mapping, *_ = playback.load_mapping(request, request.POST.get("episode", ""))
    duration = request.POST.get("duration", "")
    if not duration.isascii() or not duration.isdigit() or len(duration) > 5 or not 1 <= int(duration) <= 86400:
        return HttpResponseBadRequest()
    anime = mapping.state.anime_id
    key = f"op:{anime}:{mapping.number}:{int(duration)}"
    result = cache.get(key)
    if result is None:
        try:
            result = lookup(anime, mapping.number, int(duration))
        except (shikimori.ShikimoriError, OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError):
            result = {}
        cache.set(key, result, 86400 if result else 300)
    return JsonResponse(result)
