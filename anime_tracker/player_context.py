"""Keep the file picker, search and player together across redirects in one tab."""
from datetime import timedelta
from functools import wraps
from uuid import uuid4

from django.http import Http404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import PlayerContext


def start(request):
    now = timezone.now()
    request.player_key = uuid4().hex
    request.player_data = {}
    request.player_context = PlayerContext(
        key=request.player_key, owner=request.user, session_digest=digest(request),
        expires=now + timedelta(hours=12),
    )


def digest(request):
    return salted_hmac("afime.player", request.session.session_key, algorithm="sha256").hexdigest()


def scoped(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        key = request.GET.get("ctx")
        request.player_key = ""
        # Old links to /player/watch/<index>/ still use the original session.
        request.player_data = request.session
        request.player_context = None
        # A legacy form has no query string. Resolve its original search by
        # release id, keeping its active file in the unscoped browser session.
        release = request.POST.get("release", "")
        if not key and len(release) == 64:
            row = PlayerContext.objects.filter(
                pk=release[:32], owner=request.user, session_digest=digest(request), expires__gt=timezone.now(),
            ).first()
            if row and release in row.data.get("releases", {}).get("results", {}):
                request.player_data["releases"] = row.data["releases"]
        if key == "new" and request.method == "POST":
            start(request)
        elif key:
            row = PlayerContext.objects.filter(
                pk=key, owner=request.user, session_digest=digest(request), expires__gt=timezone.now(),
            ).first()
            if row is None:
                raise Http404
            request.player_context = row
            request.player_key = key
            request.player_data = row.data
        response = view(request, *args, **kwargs)
        row = request.player_context
        if row and response.status_code < 400:
            if row._state.adding or getattr(request, "player_dirty", False):
                row.data = request.player_data
                row.save()
            if response.status_code == 302 and response.url.startswith(("/player/watch/", "/player/files/")):
                response["Location"] += "?ctx=" + row.key
        return response
    return wrapper


def save(request, key, value):
    request.player_data[key] = value
    request.player_dirty = True
