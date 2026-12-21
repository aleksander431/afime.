from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import mkv_player, player, transcoding
from .models import CastStream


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
    return JsonResponse({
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
    valid = {f"quality/{q}/master.m3u8" for q in ("auto", *transcoding.RATES)}
    valid.add("master.m3u8" if grant.audio else "video")
    if match.kwargs["asset"] not in valid:
        raise Http404
    return JsonResponse({"stop": reverse("cast-stop", args=[grant.pk])})


@never_cache
@login_required
@require_POST
def stop(request, pk):
    CastStream.objects.filter(pk=pk, owner=request.user).delete()
    return HttpResponse(status=204)


@never_cache
@require_http_methods(["GET", "HEAD", "OPTIONS"])
def media(request, pk, asset):
    # Cast receivers fetch without browser cookies. Keep CORS limited to this capability URL.
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
    else:
        grant = get_object_or_404(CastStream, pk=pk, expires_at__gt=timezone.now(), owner__is_active=True)
        if asset.startswith("quality/"):
            response = transcoding.serve(
                request, (grant.info_hash, grant.file_index, grant.external_audio),
                grant.audio or "0", asset.removeprefix("quality/"), grant.pk.hex,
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
