"""Guest passes only grant access to the current media of one room."""
from time import monotonic
from uuid import uuid4

from django.core import signing
from django.http import Http404
from django.utils import timezone

from .models import RoomInvitation


def active():
    return RoomInvitation.objects.filter(expires_at__gt=timezone.now(), owner__is_active=True)


def invite_key(invite):
    return signing.Signer(salt="room-invitation").sign(str(invite.pk))


def invitation(key):
    try:
        pk = signing.Signer(salt="room-invitation").unsign(key)
    except signing.BadSignature:
        return None
    return active().select_related("room").filter(pk=pk).first()


def guest_token(request, invite, kind):
    if not request.session.session_key:
        request.session.create()
    payload = [invite.pk, invite.room.media_revision, uuid4().hex]
    return "guest." + signing.dumps(payload, salt=f"guest-{kind}:{request.session.session_key}")


def guest_media(request, token, kind):
    if not request.session.session_key:
        raise Http404
    try:
        pk, revision, viewer = signing.loads(
            token.removeprefix("guest."), salt=f"guest-{kind}:{request.session.session_key}",
        )
    except signing.BadSignature as error:
        raise Http404 from error
    access = active().filter(pk=pk, room__media_revision=revision)
    invite = access.select_related("room").first()
    if not invite:
        raise Http404
    request.guest_access = (pk, revision, invite.expires_at)
    return invite.room, viewer


def protect_stream(request, response):
    if not hasattr(request, "guest_access"):
        return response
    pk, revision, expiry = request.guest_access
    chunks = response.streaming_content

    def permitted_chunks():
        next_check = monotonic() + 1
        for chunk in chunks:
            if timezone.now() >= expiry:
                break
            if monotonic() >= next_check:
                if not active().filter(pk=pk, room__media_revision=revision).exists():
                    break
                next_check = monotonic() + 1
            yield chunk

    # Keep the server from bypassing the iterator via wsgi.file_wrapper.
    response.file_to_stream = None
    response.streaming_content = permitted_chunks()
    return response
