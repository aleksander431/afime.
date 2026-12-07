from time import time_ns

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import playback
from .models import MagnetPlayback


def last_file(user):
    return MagnetPlayback.objects.filter(user=user).first()


def token_salt(request):
    return f"magnet-playback:{request.user.pk}:{request.session.session_key}"


def open_file(request, torrent, index):
    info_hash = torrent["hash"]
    file_name = torrent["files"][str(index)]["name"]
    with transaction.atomic():
        record, _ = MagnetPlayback.objects.select_for_update().get_or_create(
            user=request.user, defaults={"info_hash": info_hash, "file_index": index, "file_name": file_name},
        )
        if (record.info_hash, record.file_index) != (info_hash, index):
            record.position_seconds = 0
        record.info_hash = info_hash
        record.file_index = index
        record.file_name = file_name
        record.playback_run = max(time_ns(), record.playback_run + 1)
        record.playback_sequence = 0
        record.save()
    return {
        "magnet_progress_token": signing.dumps(record.playback_run, salt=token_salt(request)),
        "resume_at": record.position_seconds,
        "magnet_next": playback.next_in_collection(torrent["files"], index),
    }


@never_cache
@login_required
@require_POST
def save(request):
    values = playback.progress_values(request.POST)
    if values is None:
        return HttpResponseBadRequest()
    try:
        run = signing.loads(request.POST.get("token", ""), salt=token_salt(request), max_age=12 * 60 * 60)
    except signing.BadSignature as error:
        raise Http404 from error
    position, _, sequence, ended = values
    MagnetPlayback.objects.filter(user=request.user, playback_run=run, playback_sequence__lt=sequence).update(
        position_seconds=0 if ended else position, playback_sequence=sequence,
    )
    return HttpResponse(status=204)
