"""Server-side feature boundary and personal media library for Lite."""
from django.conf import settings
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.deprecation import MiddlewareMixin

from . import playback
from .models import LitePlayback


SHARED = {
    "home", "tv", "history", "history-forget", "offline-worker", "health",
    "login", "logout", "account", "account-link", "player-magnet",
    "player-magnet-progress", "player-files", "player-change-file", "player-watch",
    "player-stream", "player-script", "player-mkv-tracks", "player-mkv-hls",
    "player-heartbeat", "quality", "quality-preview",
}
SEARCH = {"player", "player-select", "player-restore-source", "player-release-dubs", "player-retry-source"}


class ModeMiddleware(MiddlewareMixin):
    def process_view(self, request, view, args, kwargs):
        if not settings.LITE:
            return
        match = request.resolver_match
        name = match.url_name or ""
        if match.namespace == "admin" or name in SHARED or name.startswith(("watch-room", "room-", "cast-", "player-mkv-")):
            return
        if settings.LITE_SEARCH and name in SEARCH:
            return
        if name == "player-select" and request.method == "POST":
            return
        if name == "player" and request.GET.get("source") == "rutracker":
            return
        if name == "player":
            return redirect("player-magnet")
        raise Http404


def library(request, *, history=False, tv=False):
    rows = LitePlayback.objects.filter(user=request.user).order_by("-updated_at", "-pk")
    if not history:
        rows = rows.filter(finished=False)[:6]
    page = Paginator(rows, 24).get_page(request.GET.get("page"))
    for item in page:
        item.position = playback.format_position(item.position_seconds)
        item.length = playback.format_position(item.duration_seconds)
    from .player import MAX_MAGNET_LENGTH
    return render(request, "lite.html", {
        "page": page, "history": history, "tv": tv, "magnet_max_length": MAX_MAGNET_LENGTH,
    })
