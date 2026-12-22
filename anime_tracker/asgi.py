"""Keep synchronous streaming responses on WSGI threads, serve room sockets on the event loop."""
import asyncio
import json
import re
from io import BytesIO

from a2wsgi import WSGIMiddleware
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import DisallowedHost
from django.core.handlers.asgi import ASGIRequest
from django.db import close_old_connections, transaction
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

from .wsgi import application as django_app
from . import monitoring, accounts, room_access, watch_room
from .models import RoomInvitation, WatchRoom


http = WSGIMiddleware(django_app, workers=16)
# One ASGI process per home server. Enqueue notifications only after the DB commit.
listeners = set()


def notify(sender, instance, using, **kwargs):
    # Capture the PK before Django clears it on deleted invitations.
    pk = instance.pk

    def committed():
        for loop, event, room_id, invite_id in listeners.copy():
            if sender is RoomInvitation:
                if invite_id != pk:
                    continue
            elif room_id is not None and room_id != pk:
                continue
            if not loop.is_closed():
                loop.call_soon_threadsafe(event.set)

    transaction.on_commit(committed, using=using)


post_save.connect(notify, sender=WatchRoom)
post_delete.connect(notify, sender=RoomInvitation)


@sync_to_async(thread_sensitive=False)
def read_state(scope, guest_id):
    close_old_connections()
    try:
        return snapshot(scope, guest_id, with_room=True)
    finally:
        close_old_connections()


def snapshot(scope, guest_id, *, with_room=False):
    try:
        scheme = "https" if scope["scheme"] == "wss" else "http"
        request = ASGIRequest({**scope, "scheme": scheme, "method": "GET"}, BytesIO())
        if request.headers.get("Origin") != f"{request.scheme}://{request.get_host()}":
            return None
        SessionMiddleware(lambda r: None).process_request(request)
        if guest_id:
            if not request.session.get(f"room-pass-{guest_id}"):
                return None
            invite = room_access.active().select_related("room").filter(pk=guest_id).first()
            if not invite:
                return None
            room = invite.room
        else:
            user = get_user(request)
            if not user.is_authenticated or request.session.get(accounts.SESSION_VERSION, 0) != accounts.session_version(user.pk):
                return None
            room = watch_room.current_room()
        state = watch_room.room_state(room, timezone.now())
        return (room.pk, state) if with_room else state
    except DisallowedHost:
        return None


async def application(scope, receive, send):
    if scope["type"] == "lifespan":
        return await monitoring.lifespan(receive, send)
    if scope["type"] != "websocket":
        return await http(scope, receive, send)
    match = re.fullmatch(r"/together/(?:guest/([0-9]{1,18})/)?live/", scope["path"])
    if (await receive())["type"] != "websocket.connect" or not match:
        await send({"type": "websocket.close", "code": 4403})
        return
    changed = asyncio.Event()
    guest = match[1]
    # Register before the first DB read so a concurrent commit cannot be missed.
    listener = (asyncio.get_running_loop(), changed, None if guest else watch_room.ROOM_ID,
                int(guest) if guest else None)
    listeners.add(listener)
    incoming = None
    try:
        while True:
            changed.clear()
            result = await read_state(scope, guest)
            if result is None:
                await send({"type": "websocket.close", "code": 4403})
                return
            room_id, state = result
            if listener[2] != room_id:
                previous = listener
                listener = (*previous[:2], room_id, previous[3])
                listeners.add(listener)
                listeners.discard(previous)
            if incoming is None:
                await send({"type": "websocket.accept"})
                incoming = asyncio.create_task(receive())
            await send({"type": "websocket.send", "text": json.dumps(state)})
            wake = asyncio.create_task(changed.wait())
            try:
                await asyncio.wait((incoming, wake), timeout=15, return_when=asyncio.FIRST_COMPLETED)
            finally:
                wake.cancel()
            if incoming.done():
                if incoming.result()["type"] != "websocket.disconnect":
                    await send({"type": "websocket.close", "code": 1008})
                return
    finally:
        listeners.discard(listener)
        if incoming:
            incoming.cancel()
