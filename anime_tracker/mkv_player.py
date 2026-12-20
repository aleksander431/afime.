import re
from http.client import HTTPException
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from django.core import signing
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import dubs, media_services
from .room_access import guest_media, protect_stream


TOKEN_AGE = 12 * 60 * 60
PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
MEDIA_ERROR = "TorrServer не смог подготовить дорожки."
ASSETS = {
    "hls-1.7.3.min.js": Path(__file__).resolve().parents[1] / "vendor" / "hls.min.js",
    "mkv.js": Path(__file__).with_name("mkv.js"),
}
PLAYLIST_PATH = re.compile(r"video\.m3u8|subs/[0-9]+\.m3u8")
MEDIA_PATH = re.compile(r"init\.mp4|seg/[0-9]+\.m4s|subs/[0-9]+/[0-9]+\.vtt")


def salt(request):
    return f"mkv-player:{request.session.session_key}"


def media_token(request, info_hash, index, external_audio=()):
    return signing.dumps([info_hash, index, uuid4().hex, external_audio], salt=salt(request), compress=True)


def load_token(request, token):
    if token.startswith("guest."):
        room, viewer = guest_media(request, token, "mkv")
        return room.info_hash, room.file_index, viewer, room.external_audio
    if not request.user.is_authenticated and not request.session.get("torrent"):
        raise Http404
    try:
        media = signing.loads(token, salt=salt(request), max_age=TOKEN_AGE)
    except signing.BadSignature as error:
        raise Http404 from error
    return (*media, []) if len(media) == 3 else media


@require_GET
def script(request, filename):
    try:
        handle = ASSETS[filename].open("rb")
    except (KeyError, OSError) as error:
        raise Http404 from error
    return FileResponse(handle, content_type="application/javascript")


@never_cache
@require_GET
def tracks(request, token):
    info_hash, index, _, external_audio = load_token(request, token)
    try:
        probe = media_services.probe_mkv(info_hash, index)
    except media_services.MediaServiceError:
        probe = None
    all_tracks = probe.get("Tracks") if isinstance(probe, dict) else None
    if not isinstance(all_tracks, list):
        if not external_audio:
            return JsonResponse({"error": MEDIA_ERROR}, status=502)
        all_tracks = []
    audio = [
        {"id": track["Index"], "title": track.get("Title"), "language": track.get("Language")}
        for track in all_tracks
        if isinstance(track, dict) and track.get("Type") == "audio"
        and type(track.get("Index")) is int and 0 <= track["Index"] <= 1024
    ]
    for track in audio:
        if studios := dubs.find_studios(track["title"]):
            track["dubs"] = studios
    if external_audio and not audio:
        audio.append({"id": 0, "title": "Исходный звук"})
    return JsonResponse({"audio": audio + external_audio})


@never_cache
@require_GET
def hls(request, token, audio, asset, attempt=0):
    media = load_token(request, token)
    route = {"token": token, "audio": audio, "asset": "video.m3u8"}
    if attempt:
        route["attempt"] = attempt
    return serve_hls(request, media, audio, asset, reverse("player-mkv-hls", kwargs=route), attempt)


def serve_hls(request, media, audio, asset, prefix, attempt=0):
    info_hash, index, viewer, external_audio = media
    if attempt > 9999:
        raise Http404
    master_params = {"index": index}
    uses_mka = audio.startswith("mka-") and any(track["id"] == audio for track in external_audio)
    if uses_mka:
        audio_index = 0
        master_params["audioFile"] = audio.removeprefix("mka-")
    elif re.fullmatch(r"[0-9]{1,4}", audio) and int(audio) <= 1024:
        audio_index = int(audio)
        audio = str(audio_index)
    else:
        raise Http404
    if attempt:
        viewer = uuid5(NAMESPACE_URL, f"{viewer}:{attempt}").hex
    session = f"{viewer}-{audio}"
    task_id = f"{info_hash}.{session}"
    is_master = asset == "master.m3u8"
    is_playlist = is_master or PLAYLIST_PATH.fullmatch(asset)
    if not is_playlist and not MEDIA_PATH.fullmatch(asset):
        raise Http404

    try:
        if is_master:
            with media_services.open_mkv_hls(
                info_hash, asset, {**master_params, "audio": audio_index, "sid": session},
                external_audio=uses_mka,
            ) as upstream:
                playlist = upstream.read(128 * 1024).decode("utf-8")
            if not playlist.startswith("#EXTM3U"):
                raise media_services.MediaServiceError(MEDIA_ERROR)
            playlist = playlist.replace(f"/gst/{task_id}/", prefix.removesuffix("video.m3u8"))
            return HttpResponse(playlist, content_type=PLAYLIST_TYPE)
        upstream = media_services.open_mkv_hls(task_id, asset, {"audio": audio_index}, external_audio=uses_mka)
    except (media_services.MediaServiceError, HTTPException, OSError, UnicodeError):
        return HttpResponse(MEDIA_ERROR, status=502, content_type="text/plain; charset=utf-8")

    if is_playlist:
        content_type = PLAYLIST_TYPE
    elif asset.endswith(".vtt"):
        content_type = "text/vtt; charset=utf-8"
    else:
        content_type = "video/mp4"
    headers = {}
    if "Content-Length" in upstream.headers:
        headers["Content-Length"] = upstream.headers["Content-Length"]
    return protect_stream(request, FileResponse(upstream, content_type=content_type, headers=headers))
