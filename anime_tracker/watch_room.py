from time import time
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import media_services, mkv_player, playback, player
from .models import WatchRoom


ROOM_ID = 1
CANDIDATE = "watch_room_candidate"


class PlaybackCommand(forms.Form):
    action = forms.ChoiceField(choices=[(action, action) for action in ("play", "pause", "seek")])
    position = forms.FloatField(min_value=0, max_value=playback.MAX_SECONDS)
    revision = forms.IntegerField(min_value=0, max_value=2**63 - 1)


def current_room():
    return WatchRoom.objects.filter(pk=ROOM_ID).first() or WatchRoom(pk=ROOM_ID)


def room_state(room, now):
    position = room.position
    if not room.paused:
        position += max(0, (now - room.updated_at).total_seconds())
    return {
        "media_revision": room.media_revision,
        "revision": room.revision,
        "position": min(position, playback.MAX_SECONDS),
        "paused": room.paused,
    }


@never_cache
@login_required
@require_GET
def index(request):
    room = current_room()
    context = {
        "room": room, "magnet_max_length": player.MAX_MAGNET_LENGTH,
        "has_candidate": bool(request.session.get(CANDIDATE)),
    }
    if room.media_revision:
        context["token"] = player.stream_token(request, room.info_hash, room.file_index, room.file_name, room.content_type)
        if room.content_type == "video/x-matroska":
            context["mkv"] = mkv_player.media_token(request, room.info_hash, room.file_index, room.external_audio)
    return render(request, "watch_room/index.html", context)


@never_cache
@login_required
@require_GET
def state(request):
    room = current_room()
    return JsonResponse(room_state(room, timezone.now()))


@never_cache
@login_required
@require_POST
def command(request):
    form = PlaybackCommand(request.POST)
    if not form.is_valid():
        return JsonResponse({"error": "Недопустимая команда воспроизведения."}, status=400)
    action = form.cleaned_data["action"]
    with transaction.atomic():
        room = WatchRoom.objects.select_for_update().filter(pk=ROOM_ID).first()
        if room is None or not room.media_revision:
            return JsonResponse({"error": "Сначала выберите видео."}, status=400)
        now = timezone.now()
        if room.revision != form.cleaned_data["revision"]:
            return JsonResponse(room_state(room, now), status=409)
        room.position = form.cleaned_data["position"]
        if action != "seek":
            room.paused = action == "pause"
        room.revision += 1
        room.updated_at = now
        room.save(update_fields=["position", "paused", "revision", "updated_at"])
        return JsonResponse(room_state(room, now))


@never_cache
@login_required
@require_POST
def prepare(request):
    release = player.manual_release(request.POST.get("magnet", ""))
    if not release:
        messages.error(request, "Вставьте magnet-ссылку с хешем BitTorrent (btih).")
        return redirect("watch-room")
    try:
        info_hash = media_services.add_release(release).lower()
    except media_services.MediaServiceError as error:
        messages.error(request, str(error))
        return redirect("watch-room")
    request.session[CANDIDATE] = {"id": uuid4().hex, "hash": info_hash, "deadline": time() + 45}
    return redirect("watch-room")


@never_cache
@login_required
@require_GET
def files(request):
    candidate = request.session.get(CANDIDATE)
    if not candidate:
        return render(request, "watch_room/files.html")
    try:
        stats = media_services.torrent_request(action="get", hash=candidate["hash"]).get("file_stats") or []
    except media_services.MediaServiceError as error:
        return render(request, "watch_room/files.html", {"error": str(error)})
    if not stats:
        if time() < candidate["deadline"]:
            return render(request, "watch_room/files.html", {"pending": True})
        return render(request, "watch_room/files.html", {"error": "TorrServer не получил список файлов."})
    videos = media_services.video_files(stats)
    if not videos:
        return render(request, "watch_room/files.html", {"error": "В раздаче нет поддерживаемых видеофайлов."})
    return render(request, "watch_room/files.html", {
        "candidate_id": candidate["id"], "files": player.sorted_files({"files": videos}),
    })


@never_cache
@login_required
@require_POST
def select_file(request):
    candidate = request.session.get(CANDIDATE)
    if not candidate or candidate["id"] != request.POST.get("candidate"):
        raise Http404
    try:
        stats = media_services.torrent_request(action="get", hash=candidate["hash"]).get("file_stats") or []
    except media_services.MediaServiceError as error:
        messages.error(request, str(error))
        return redirect("watch-room")
    file_index = request.POST.get("file", "")
    video_files = media_services.video_files(stats)
    file = video_files.get(file_index)
    if file is None:
        raise Http404
    index = int(file_index)
    audio = {"files": video_files, "audio_files": media_services.mka_files(stats)}
    external_audio = playback.external_audio(audio, index) if file["type"] == "video/x-matroska" else []
    with transaction.atomic():
        room, _ = WatchRoom.objects.select_for_update().get_or_create(pk=ROOM_ID)
        room.info_hash = candidate["hash"]
        room.file_index = index
        room.file_name = file["name"]
        room.content_type = file["type"]
        room.external_audio = external_audio
        room.position = 0
        room.paused = True
        room.revision += 1
        room.media_revision = room.revision
        room.updated_at = timezone.now()
        room.save()
    request.session.pop(CANDIDATE, None)
    return redirect("watch-room")
