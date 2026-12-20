from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import mkv_player, player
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

    now = timezone.now()
    CastStream.objects.filter(expires_at__lte=now).delete()
    grant = CastStream.objects.create(
        owner=request.user, expires_at=now + timedelta(hours=6),
        info_hash=info_hash, file_index=index, file_name=name, content_type=content_type,
        audio=audio, external_audio=external,
    )
    return JsonResponse({
        "path": reverse("cast-media", args=[grant.pk, "master.m3u8" if audio else "video"]),
        "type": mkv_player.PLAYLIST_TYPE if audio else content_type,
        "stop": reverse("cast-stop", args=[grant.pk]),
    })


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
        if grant.audio:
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
