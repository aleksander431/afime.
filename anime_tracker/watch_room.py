from datetime import timedelta
from time import time
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import media_services, mkv_player, playback, player, preferences, room_access, rutracker_search
from .models import RoomInvitation, WatchRoom, WatchRoomPresence


ROOM_ID = 1
CANDIDATE = "watch_room_candidate"
PRESENCE_TIMEOUT = timedelta(seconds=45)
VISIT_RETENTION = timedelta(minutes=5)
STATUS_PRIORITY = {status: index for index, status in enumerate(WatchRoomPresence.Status.values)}


class PlaybackCommand(forms.Form):
    action = forms.ChoiceField(choices=[(action, action) for action in (
        "play", "pause", "seek", "auto-on", "auto-off", "cancel-next",
    )])
    position = forms.FloatField(min_value=0, max_value=playback.MAX_SECONDS)
    revision = forms.IntegerField(min_value=0, max_value=2**63 - 1)


class PresenceEvent(forms.Form):
    action = forms.ChoiceField(choices=[(action, action) for action in ("enter", "heartbeat", "leave")])
    visit = forms.UUIDField()
    status = forms.ChoiceField(choices=WatchRoomPresence.Status.choices, required=False)


class ShareVideo(forms.Form):
    token = forms.CharField()
    mkv = forms.CharField(required=False)
    position = forms.FloatField(min_value=0, max_value=playback.MAX_SECONDS)
    replace_revision = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)


def current_room():
    return WatchRoom.objects.filter(pk=ROOM_ID).first() or WatchRoom(pk=ROOM_ID)


def series_title(name):
    label = playback.episode_label(name)
    if not label:
        return name
    season, number = label
    return f"Сезон {season} · Серия {number}" if season is not None else f"Серия {number}"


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


def set_room_video(room, info_hash, index, file, external_audio, *, position=0, paused=True):
    room.info_hash = info_hash
    room.file_index = index
    room.file_name = file["name"]
    room.content_type = file["type"]
    room.external_audio = external_audio
    room.position = position
    room.paused = paused
    room.revision += 1
    room.media_revision = room.revision
    room.updated_at = timezone.now()
    room.save()


@never_cache
@login_required
@require_GET
def index(request):
    room = current_room()
    context = {
        "invites": invite_list(request),
        "room": room, "magnet_max_length": player.MAX_MAGNET_LENGTH,
        "track_scope": f"{request.user.pk}:{room.info_hash}",
        "has_candidate": bool(request.session.get(CANDIDATE)), "room_magnet": room_magnet(room),
    }
    if room.media_revision:
        context["current_title"] = series_title(room.file_name)
        context["token"] = player.stream_token(request, room.info_hash, room.file_index, room.file_name, room.content_type)
        if room.content_type == "video/x-matroska":
            prefs = preferences.current(request.user)
            context["preferred_dub"] = prefs.studio or prefs.last_studio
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

    presence = {"last_seen": now, "status": form.cleaned_data["status"] or WatchRoomPresence.Status.PRESENT}
    if not visits.filter(**identity, has_left=False, last_seen__lt=now).update(**presence):
        visits.get_or_create(**identity, defaults=presence)
    if action == "enter":
        visits.filter(last_seen__lt=now - VISIT_RETENTION).delete()

    active = visits.filter(last_seen__gt=now - PRESENCE_TIMEOUT, has_left=False, user__is_active=True)
    participants = {}
    for name, status in active.order_by("user__username").values_list("user__username", "status").distinct():
        if name not in participants or STATUS_PRIORITY[status] < STATUS_PRIORITY[participants[name]]:
            participants[name] = status
    activity = {name: WatchRoomPresence.Status(status).label for name, status in participants.items()}
    return JsonResponse({"participants": list(participants), "activity": activity})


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
def search(request):
    query = request.POST.get("q", "").strip()
    rows = []
    error = ""
    if not 1 <= len(query) <= 200:
        error = "Введите название длиной до 200 символов."
    else:
        try:
            rows = rutracker_search.search(query)
        except media_services.MediaServiceError as exc:
            return render(request, "watch_room/results.html", {
                "error": str(exc), "tracker_url": rutracker_search.search_url(query),
            })
    for row in rows:
        row["ticket"] = signing.dumps([row["direct_topic"], row["title"]],
                                      salt=f"room-search:{request.user.pk}")
    return render(request, "watch_room/results.html", {"rows": rows, "error": error})


@never_cache
@login_required
@require_POST
def prepare(request):
    if "ticket" in request.POST:
        try:
            topic, title = signing.loads(request.POST["ticket"], salt=f"room-search:{request.user.pk}", max_age=600)
            release = rutracker_search.resolve({"direct_topic": topic, "title": title})
        except signing.BadSignature:
            messages.error(request, "Выдача устарела. Повторите поиск.")
            return redirect("watch-room")
        except media_services.MediaServiceError as error:
            messages.error(request, str(error))
            return redirect("watch-room")
    else:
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
@require_POST
def share(request):
    form = ShareVideo(request.POST)
    if not form.is_valid():
        raise Http404
    data = form.cleaned_data
    info_hash, index, name, content_type = player.load_stream_token(request, data["token"])
    external_audio = []
    if content_type == "video/x-matroska" and data["mkv"]:
        mkv_hash, mkv_index, _, external_audio = mkv_player.load_token(request, data["mkv"])
        if (mkv_hash, mkv_index) != (info_hash, index):
            raise Http404

    with transaction.atomic():
        room, _ = WatchRoom.objects.select_for_update().get_or_create(pk=ROOM_ID)
        if (room.info_hash, room.file_index) != (info_hash, index):
            if room.media_revision and data["replace_revision"] != room.media_revision:
                return render(request, "watch_room/share.html", {
                    "room": room, "name": name, "video": data,
                    "room_changed": data["replace_revision"] is not None,
                })
            set_room_video(
                room, info_hash, index, {"name": name, "type": content_type}, external_audio,
                position=data["position"],
            )
    request.session.pop(CANDIDATE, None)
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
    for file in videos.values():
        file["series_title"] = series_title(file["name"])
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
        set_room_video(room, info_hash, index, file, external_audio, paused=not start_next)
    request.session.pop(CANDIDATE, None)
    return redirect("watch-room")


def invite_list(request):
    links = room_access.active().filter(owner=request.user, room_id=ROOM_ID).order_by("-pk")
    for link in links:
        path = reverse("room-join", args=[room_access.invite_key(link)])
        link.url = request.build_absolute_uri(path)
        yield link


@never_cache
@login_required
@require_POST
def invitations(request):
    if request.POST.get("revoke"):
        pk = request.POST["revoke"]
        if not pk.isdecimal() or len(pk) > 18:
            return HttpResponse(status=400)
        deleted, _ = RoomInvitation.objects.filter(
            owner=request.user, room_id=ROOM_ID, pk=pk,
        ).delete()
        if not deleted:
            raise Http404
    else:
        try:
            minutes = forms.IntegerField(min_value=1, max_value=10080).clean(request.POST.get("minutes"))
        except forms.ValidationError:
            return HttpResponse(status=400)
        room, _ = WatchRoom.objects.get_or_create(pk=ROOM_ID)
        now = timezone.now()
        links = RoomInvitation.objects.filter(owner=request.user, room=room)
        links.filter(expires_at__lte=now).delete()
        RoomInvitation.objects.create(owner=request.user, room=room, expires_at=now + timedelta(minutes=minutes))
    return render(request, "watch_room/links.html", {"invites": invite_list(request)})


@never_cache
@require_GET
def join(request, key):
    invite = room_access.invitation(key)
    if not invite:
        return render(request, "watch_room/guest.html", status=410)
    request.session[f"room-pass-{invite.pk}"] = True
    response = redirect("room-guest", pk=invite.pk)
    response["Referrer-Policy"] = "no-referrer"
    return response


@never_cache
@require_GET
def guest(request, pk):
    invite = None
    if request.session.get(f"room-pass-{pk}"):
        invite = room_access.active().select_related("room").filter(pk=pk).first()
    if not invite:
        return render(request, "watch_room/guest.html", status=410)
    room = invite.room
    if request.GET.get("state"):
        return JsonResponse(room_state(room, timezone.now()))
    context = {
        "invite": invite, "room": room,
        "remaining_ms": max(0, int((invite.expires_at - timezone.now()).total_seconds() * 1000)),
    }
    if room.media_revision:
        context["token"] = room_access.guest_token(request, invite, "stream")
        if room.content_type == "video/x-matroska":
            context["mkv"] = room_access.guest_token(request, invite, "mkv")
    return render(request, "watch_room/guest.html", context)
