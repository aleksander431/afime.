from datetime import timedelta
from shutil import disk_usage

import psutil
from django.conf import settings
from django.contrib.admin import AdminSite
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods

from . import cast_reports, integrations, media_services, monitoring, transcoding, viewing
from .models import ServerSample, SyncState


class TrackerAdminSite(AdminSite):
    index_template = "admin/tracker_index.html"

    def get_urls(self):
        return [
            path("integrations/history/", self.admin_view(self.history), name="server-history"),
            path("integrations/metrics/", self.admin_view(self.metrics), name="server-metrics"),
            path("integrations/", self.admin_view(self.integrations_view), name="integrations"),
            *super().get_urls(),
        ]

    @method_decorator(require_http_methods(["GET"]))
    def history(self, request):
        if not request.user.has_perm("anime_tracker.view_integrationcheck"):
            raise PermissionDenied
        now = timezone.now()
        rows = ServerSample.objects.filter(at__gte=now - timedelta(days=1)).order_by("at")
        return JsonResponse({"casts": cast_reports.recent(), "now": now, "samples": list(rows.values()), "messages": monitoring.MESSAGES})

    @method_decorator(require_http_methods(["GET"]))
    def metrics(self, request):
        if not request.user.has_perm("anime_tracker.view_integrationcheck"):
            raise PermissionDenied
        data = cache.get("afime-server-metrics")
        if data is None:
            data = {"transcode": transcoding.metrics()}
            try:
                data["cpu"] = psutil.cpu_percent(interval=0.15)
                memory = psutil.virtual_memory()
                data.update(used=memory.total - memory.available, total=memory.total)
            except (OSError, psutil.Error):
                pass
            try:
                data.update(media_services.torrent_metrics())
            except media_services.MediaServiceError:
                pass
            cache.set("afime-server-metrics", data, 5)
        return JsonResponse({**data, "watching": viewing.active()})

    @method_decorator(require_http_methods(["GET", "HEAD", "POST"]))
    def integrations_view(self, request):
        if not request.user.has_perm("anime_tracker.view_integrationcheck"):
            raise PermissionDenied
        if request.method == "POST":
            integrations.check_integrations()
            return redirect("admin:integrations")
        try:
            disk = disk_usage(".")
        except OSError:
            disk = None
        return TemplateResponse(request, "admin/integrations.html", {
            **self.each_context(request),
            "title": "Интеграции",
            "disk": disk,
            "sync_states": [] if settings.LITE else SyncState.objects.order_by("name"),
            "rows": integrations.snapshots(),
        })
