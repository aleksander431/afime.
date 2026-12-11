from datetime import timedelta
from time import time
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import media_services, mkv_player, playback, player
from .models import WatchRoom, WatchRoomPresence


ROOM_ID = 1
CANDIDATE = "watch_room_candidate"
PRESENCE_TIMEOUT = timedelta(seconds=45)
VISIT_RETENTION = timedelta(minutes=5)


class PlaybackCommand(forms.Form):
    action = forms.ChoiceField(choices=[(action, action) for action in (
        "play", "pause", "seek", "auto-on", "auto-off", "cancel-next",
    )])
    position = forms.FloatField(min_value=0, max_value=playback.MAX_SECONDS)
    revision = forms.IntegerField(min_value=0, max_value=2**63 - 1)


class PresenceEvent(forms.Form):
    action = forms.ChoiceField(choices=[(action, action) for action in ("enter", "heartbeat", "leave")])
    visit = forms.UUIDField()


def current_room():
    return WatchRoom.objects.filter(pk=ROOM_ID).first() or WatchRoom(pk=ROOM_ID)


def room_magnet(room):
    return f"magnet:?xt=urn:btih:{room.info_hash}" if room.info_hash else ""


def room_state(room, now):
    position = room.position
    if not room.paused:
        position += max(0, (now - room.updated_at).total_seconds())
    return {
        "media_revision": room.media_revision,
        "revision": room.revision,
        "position": min(position, playback.MAX_SECONDS),
        "paused": room.paused,
        "auto_next": room.auto_next,
        "next_cancelled": bool(room.media_revision and room.cancelled_next_media == room.media_revision),
    }


@never_cache
@login_required
@require_GET
def index(request):
    room = current_room()
    context = {
        "room": room, "magnet_max_length": player.MAX_MAGNET_LENGTH,
        "track_scope": room.info_hash,
        "has_candidate": bool(request.session.get(CANDIDATE)), "room_magnet": room_magnet(room),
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
def presence(request):
    form = PresenceEvent(request.POST)
    if not form.is_valid():
        return JsonResponse({"error": "Недопустимое событие комнаты."}, status=400)

    action = form.cleaned_data["action"]
    identity = {"user": request.user, "visit": form.cleaned_data["visit"]}
    visits = WatchRoomPresence.objects
    now = timezone.now()
    if action == "leave":
        # A queued heartbeat must not bring a closed tab back into the room.
        visits.update_or_create(**identity, defaults={"last_seen": now, "has_left": True})
        return HttpResponse(status=204)

    if not visits.filter(**identity, has_left=False, last_seen__lt=now).update(last_seen=now):
        visits.get_or_create(**identity, defaults={"last_seen": now})
    if action == "enter":
        visits.filter(last_seen__lt=now - VISIT_RETENTION).delete()

    active = visits.filter(last_seen__gt=now - PRESENCE_TIMEOUT, has_left=False, user__is_active=True)
    names = active.order_by("user__username").values_list("user__username", flat=True).distinct()
    return JsonResponse({"participants": list(names)})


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
        if action in {"auto-on", "auto-off", "cancel-next"}:
            room.revision += 1
            if action == "cancel-next":
                room.cancelled_next_media = room.media_revision
                room.save(update_fields=["cancelled_next_media", "revision"])
            else:
                room.auto_next = action == "auto-on"
                room.save(update_fields=["auto_next", "revision"])
            return JsonResponse(room_state(room, now))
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
    request.session[CANDIDATE] = {
        "id": uuid4().hex, "hash": info_hash, "deadline": time() + 45,
        "restoring": info_hash == current_room().info_hash,
    }
    return redirect("watch-room")


@never_cache
@login_required
@require_GET
def files(request):
    candidate = request.session.get(CANDIDATE)
    room = current_room()
    if candidate and candidate.get("restoring") and candidate["hash"] != room.info_hash:
        candidate = None
    if not candidate and not room.media_revision:
        return render(request, "watch_room/files.html")
    info_hash = candidate["hash"] if candidate else room.info_hash
    active = bool(room.media_revision and info_hash == room.info_hash)
    problem = "TorrServer не получил список файлов."
    try:
        stats = media_services.torrent_request(action="get", hash=info_hash).get("file_stats") or []
    except media_services.MediaServiceError as error:
        stats = []
        problem = str(error)
    if not stats:
        if candidate and time() < candidate["deadline"]:
            return render(request, "watch_room/files.html", {"pending": True})
        return render(request, "watch_room/files.html", {
            "error": problem, "restore_magnet": room_magnet(room) if active else "",
        })
    videos = media_services.video_files(stats)
    if not videos:
        return render(request, "watch_room/files.html", {"error": "В раздаче нет поддерживаемых видеофайлов."})
    context = {"files": player.sorted_files({"files": videos})}
    if active:
        context.update(
            selected_file=str(room.file_index), media_revision=room.media_revision,
            has_next=playback.next_in_collection(videos, room.file_index) is not None,
        )
    else:
        context["candidate_id"] = candidate["id"]
    return render(request, "watch_room/files.html", context)


@never_cache
@login_required
@require_POST
def select_file(request):
    candidate = request.session.get(CANDIDATE)
    room = current_room()
    saved = request.POST.get("media_revision")
    if saved is not None:
        if not room.media_revision or saved != str(room.media_revision):
            messages.info(request, "Видео в комнате уже сменилось.")
            return redirect("watch-room")
        info_hash = room.info_hash
    elif candidate and not candidate.get("restoring") and candidate["id"] == request.POST.get("candidate"):
        info_hash = candidate["hash"]
    else:
        raise Http404
    try:
        stats = media_services.torrent_request(action="get", hash=info_hash).get("file_stats") or []
    except media_services.MediaServiceError as error:
        messages.error(request, str(error))
        return redirect("watch-room")
    video_files = media_services.video_files(stats)
    start_next = saved is not None and request.POST.get("next") == "1"
    if start_next:
        file_index = playback.next_in_collection(video_files, room.file_index)
        if file_index is None:
            messages.info(request, "Выберите следующую серию в списке файлов.")
            return redirect("watch-room")
    else:
        file_index = request.POST.get("file", "")
    file = video_files.get(file_index)
    if file is None:
        raise Http404
    index = int(file_index)
    audio = {"files": video_files, "audio_files": media_services.mka_files(stats)}
    external_audio = playback.external_audio(audio, index) if file["type"] == "video/x-matroska" else []
    with transaction.atomic():
        room, _ = WatchRoom.objects.select_for_update().get_or_create(pk=ROOM_ID)
        if saved is not None and saved != str(room.media_revision):
            messages.info(request, "Видео в комнате уже сменилось.")
            return redirect("watch-room")
        automatic_revision = request.POST.get("automatic_revision")
        if start_next and automatic_revision is not None and (
            automatic_revision != str(room.revision) or not room.auto_next or room.paused
            or room.cancelled_next_media == room.media_revision
        ):
            return redirect("watch-room")
        if room.info_hash == info_hash and room.file_index == index:
            request.session.pop(CANDIDATE, None)
            return redirect("watch-room")
        room.info_hash = info_hash
        room.file_index = index
        room.file_name = file["name"]
        room.content_type = file["type"]
        room.external_audio = external_audio
        room.position = 0
        room.paused = not start_next
        room.revision += 1
        room.media_revision = room.revision
        room.updated_at = timezone.now()
        room.save()
    request.session.pop(CANDIDATE, None)
    return redirect("watch-room")
