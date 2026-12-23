from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import cast_reports, monitoring, mkv_player, player, transcoding
from .models import CastStream

CAST_LEVELS = {"auto", *map(str, transcoding.RATES), *(f"low{h}" for h in transcoding.CAST_LOW_RATES)}
REPORT_LEVELS = CAST_LEVELS | {"original"}


@never_cache
@login_required
@require_POST
def start(request):
    # Only session-bound player tokens may create a receiver URL.
    info_hash, index, name, content_type = player.load_stream_token(request, request.POST.get("token", ""))
    audio, external = "", []
    if token := request.POST.get("mkv"):
        if token.startswith("guest."):
            raise Http404
        source, track_index, _, external = mkv_player.load_token(request, token)
        if (source, track_index) != (info_hash, index):
            raise Http404
        audio = request.POST.get("audio") or "0"
        if not (audio.isascii() and audio.isdecimal() and len(audio) <= 4 and int(audio) <= 1024):
            if len(audio) > 16 or not any(track["id"] == audio for track in external):
                raise Http404

    quality = request.POST.get("quality", "")
    if quality and quality not in ("auto", *map(str, transcoding.RATES)):
        raise Http404
    asset = f"quality/{quality}/master.m3u8" if quality else ("master.m3u8" if audio else "video")
    now = timezone.now()
    CastStream.objects.filter(expires_at__lte=now).delete()
    grant = CastStream.objects.create(
        owner=request.user, expires_at=now + timedelta(hours=6),
        info_hash=info_hash, file_index=index, file_name=name, content_type=content_type,
        audio=audio, external_audio=external, in_room=request.POST.get("room") == "1",
    )
    cast_reports.begin(grant, quality)
    return JsonResponse({
        "event": reverse("cast-event", args=[grant.pk]),
        "path": reverse("cast-media", args=[grant.pk, asset]),
        "type": mkv_player.PLAYLIST_TYPE if audio or quality else content_type,
        "stop": reverse("cast-stop", args=[grant.pk]),
    })


@never_cache
@login_required
@require_POST
def resume(request):
    # Never attach a different account, room or episode to a browser-wide Cast session.
    info_hash, index, _, _ = player.load_stream_token(request, request.POST.get("token", ""))
    try:
        match = resolve(request.POST.get("path", ""))
    except Resolver404 as error:
        raise Http404 from error
    if match.url_name != "cast-media":
        raise Http404
    grant = get_object_or_404(
        CastStream, pk=match.kwargs["pk"], owner=request.user, expires_at__gt=timezone.now(),
        info_hash=info_hash, file_index=index, in_room=request.POST.get("room") == "1",
    )
    valid = {f"quality/{q}/master.m3u8" for q in CAST_LEVELS}
    valid.add("master.m3u8" if grant.audio else "video")
    if match.kwargs["asset"] not in valid:
        raise Http404
    return JsonResponse({"stop": reverse("cast-stop", args=[grant.pk]), "path": request.POST["path"]})


@never_cache
@login_required
@require_POST
def event(request, pk):
    get_object_or_404(CastStream, pk=pk, owner=request.user, expires_at__gt=timezone.now())
    quality = request.POST.get("quality")
    result = request.POST.get("result")
    if quality not in REPORT_LEVELS or result not in (
        "ready", "load_failed", "no_media_session", "other"
    ):
        return HttpResponse(status=400)
    cast_reports.event(pk, "receiver", quality, result)
    return HttpResponse(status=204)


@never_cache
@login_required
@require_POST
def stop(request, pk):
    deleted, _ = CastStream.objects.filter(pk=pk, owner=request.user).delete()
    mode = request.POST.get("failed")
    if deleted and mode in REPORT_LEVELS:
        prefix = f"cast:{pk}:{mode}:"
        stages = ("segment", "playlist", "master", "head", "options")
        keys = [prefix + stage for stage in stages]
        results = cache.get_many(keys)
        cache.delete_many(keys)
        stage = next((s for s in stages if prefix + s in results), "none")
        status = results.get(prefix + stage)
        code = "cast_" + stage
        if status == 0:
            code = "cast_wait"
        elif status and status >= 400:
            code = "cast_http"
        monitoring.record(code)
        return JsonResponse({"detail": monitoring.CAST_MESSAGES[code], "stage": stage, "status": status})
    return HttpResponse(status=204)


@never_cache
@require_http_methods(["GET", "HEAD", "OPTIONS"])
def media(request, pk, asset):
    grant = get_object_or_404(CastStream, pk=pk, expires_at__gt=timezone.now(), owner__is_active=True)
    mode = "quality" if asset.startswith("quality/") else "original"
    quality = asset.split("/")[1] if mode == "quality" else mode
    if quality not in REPORT_LEVELS:
        raise Http404
    if request.method != "GET":
        stage = request.method.lower()
    elif asset.endswith("master.m3u8"):
        stage = "master"
    else:
        stage = "playlist" if asset.endswith(".m3u8") else "segment"
    key = f"cast:{pk}:{quality}:{stage}"
    try:
        response = receiver_response(request, grant, asset, key)
    except Http404:
        cast_reports.event(pk, stage, quality, 404)
        cache.set(key, 404, 120)
        raise
    except Exception:
        cast_reports.event(pk, stage, quality, 500)
        cache.set(key, 500, 120)
        raise
    if hasattr(response, "cast_encoder"):
        cast_reports.event(pk, "encoder", quality, response.cast_encoder)
    cast_reports.event(pk, stage, quality, response.status_code)
    cache.set(key, response.status_code, 120)
    return response


def receiver_response(request, grant, asset, key):
    pk = grant.pk
    # Cast receivers fetch without browser cookies. Keep CORS limited to this capability URL.
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
    else:
        cache.set(key, 0, 120)
        if asset.startswith("quality/"):
            response = transcoding.serve(
                request, (grant.info_hash, grant.file_index, grant.external_audio),
                grant.audio or "0", asset.removeprefix("quality/"), grant.pk.hex, cast=True,
            )
        elif grant.audio:
            source = (grant.info_hash, grant.file_index, grant.pk.hex, grant.external_audio)
            prefix = reverse("cast-media", args=[pk, "video.m3u8"])
            response = mkv_player.serve_hls(request, source, grant.audio, asset, prefix)
        elif asset == "video":
            response = player.serve_stream(
                request, grant.info_hash, grant.file_index, grant.file_name, grant.content_type,
            )
        else:
            raise Http404
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = "GET, HEAD, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Range, If-Range, Content-Type, Accept"
    response["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, Accept-Ranges"
    response["Cross-Origin-Resource-Policy"] = "cross-origin"
    return response
