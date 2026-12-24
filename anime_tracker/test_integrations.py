import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import IntegrationCheck, SyncState


KEY = "test-only-private-key"
TORZNAB = b"""<indexers>
  <indexer id="all" configured="true"/>
  <indexer id="rutracker" configured="true"/>
  <indexer id="anidub" configured="true"/>
  <indexer id="anidub" configured="true"/>
  <indexer id="anistar" configured="false"/>
</indexers>"""


@override_settings(
    SHIKIMORI_GRAPHQL_URL="https://shikimori.example.test/api/graphql",
    JACRED_URL="http://jacred.example.test:9117",
    JACRED_API_KEY=KEY,
    TORRSERVER_URL="http://torrserver.example.test:8090",
)
class IntegrationTests(TestCase):
    async def test_monitor_lifespan(self):
        import asyncio
        from .monitoring import lifespan

        messages = asyncio.Queue()
        await messages.put({"type": "lifespan.startup"})
        replies = asyncio.Queue()
        loop = asyncio.get_running_loop()
        def stop():
            loop.call_soon_threadsafe(messages.put_nowait, {"type": "lifespan.shutdown"})

        with patch("anime_tracker.monitoring.collect", side_effect=stop) as collect:
            await asyncio.wait_for(lifespan(messages.get, replies.put), timeout=5)
            collect.assert_called_once()
        self.assertEqual(replies.get_nowait()["type"], "lifespan.startup.complete")
        self.assertEqual(replies.get_nowait()["type"], "lifespan.shutdown.complete")

    def test_history_retention_and_permissions(self):
        from datetime import timedelta
        from collections import Counter
        from django.utils import timezone
        from . import monitoring

        url = reverse("admin:server-history")
        limited = Client()
        limited.force_login(get_user_model().objects.create_user(username="observer", is_staff=True))
        self.assertEqual(limited.get(url).status_code, 403)
        monitoring.ServerSample.objects.create(at=timezone.now() - timedelta(days=2), viewers=7)
        monitoring.CastReport.objects.create(key="old", at=timezone.now() - timedelta(days=2),
                                             quality="720", audio="0")
        monitoring.CastReport.objects.create(key="hidden", quality="1080", audio="1")
        with patch.object(monitoring, "_counts", Counter()), patch("anime_tracker.transcoding.gpu_busy", return_value=None):
            monitoring.record("private.mkv")
            monitoring.record("busy")
            monitoring.record("busy")
            monitoring.sample()
            monitoring.sample()
        self.assertEqual(monitoring.ServerSample.objects.count(), 2)
        history = self.client.get(url).json()
        self.assertEqual(monitoring.CastReport.objects.count(), 1)
        self.assertEqual(history["casts"][0]["quality"], "1080")
        self.assertNotIn("key", history["casts"][0])
        rows = history["samples"]
        self.assertEqual([row["issues"] for row in rows], [{"busy": 2}, {}])
        self.assertIsNone(rows[0]["gpu"])

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.admin = get_user_model().objects.create_superuser(username="diagnostic-admin")
        self.client.force_login(self.admin)
        self.url = reverse("admin:integrations")
        self.replies = {
            "shikimori.example.test": {"data": {"animes": [{"id": "54492"}]}},
            "/api/v1.0/conf": {"jacred": True, "configured": True, "apikey": True},
            "/torznab/api": TORZNAB,
            "/stats/torrents": [
                {"trackerName": "rutracker", "alltorrents": 12},
                {"trackerName": "anidub", "alltorrents": 0},
            ],
            "/echo": b"MatriX.151",
        }
        self.transport = self.enterContext(patch(
            "anime_tracker.integrations.opener.open", side_effect=self.respond,
        ))

    @patch("anime_tracker.integration_admin.disk_usage")
    def test_server_status_survives_disk_error(self, usage):
        usage.return_value.free = 1024
        usage.return_value.total = 4096
        SyncState.objects.create(name="release-check", failures=2)
        response = self.client.get(self.url)
        self.assertContains(response, "release-check")
        self.assertContains(response, "<td>2</td>")
        self.assertContains(response, "свободно")
        usage.side_effect = OSError()
        self.assertContains(self.client.get(self.url), "нет данных")
        self.transport.assert_not_called()

    def respond(self, request, timeout):
        url = urlsplit(request.full_url)
        if url.hostname == "shikimori.example.test":
            self.assertEqual(request.get_method(), "POST")
            self.assertIn("animes(limit: 1)", json.loads(request.data)["query"])
            reply = self.replies[url.hostname]
        else:
            if url.hostname == "jacred.example.test" and url.path != "/api/v1.0/conf":
                self.assertEqual(request.get_header("X-api-key"), KEY)
            if url.path == "/torznab/api":
                self.assertEqual(url.query, "t=indexers&configured=true")
            reply = self.replies[url.path]
        if isinstance(reply, Exception):
            raise reply
        return BytesIO(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

    @patch("anime_tracker.media_services.opener.open")
    def test_metrics_are_admin_only_and_aggregate_torrents(self, upstream):
        endpoint = reverse("admin:server-metrics")
        visitor = Client()
        visitor.force_login(get_user_model().objects.create_user(username="limited", is_staff=True))
        self.assertEqual(visitor.get(endpoint).status_code, 403)
        upstream.assert_not_called()
        upstream.return_value = BytesIO(json.dumps([
            {"download_speed": 1024.25, "active_peers": 3, "total_peers": 20, "title": "private"},
            {"download_speed": 512, "active_peers": 2}, {},
        ]).encode())
        stats = self.client.get(endpoint).json()
        self.assertEqual(json.loads(upstream.call_args.args[0].data), {"action": "list"})
        self.assertEqual((stats["peers"], stats["speed"]), (5, 1536))
        self.assertNotIn("private", str(stats))
        self.assertIn("cpu", stats)
        self.assertIn("joined", stats["transcode"]["segments"])
        self.assertIn("limit", stats["transcode"]["segments"])
        self.assertGreater(stats["total"], 0)
        self.assertEqual(self.client.get(endpoint).json(), stats)
        with patch("anime_tracker.viewing.active", return_value=[{"user": "viewer"}]):
            self.assertEqual(self.client.get(endpoint).json()["watching"], [{"user": "viewer"}])
            self.assertEqual(visitor.get(endpoint).status_code, 403)
        upstream.assert_called_once()
        cache.clear()
        upstream.side_effect = OSError()
        self.assertNotIn("speed", self.client.get(endpoint).json())

    def test_admin_keeps_bounded_check_history(self):
        self.client.post(self.url)
        row = IntegrationCheck.objects.get(pk="jacred")
        row.history *= 50
        row.save()
        self.replies["/stats/torrents"] = []
        self.client.post(self.url)
        row.refresh_from_db()
        self.assertEqual(len(row.history), 50)
        self.assertEqual([event["indexed"] for event in row.history[:2]], [0, 1])
        self.assertContains(self.client.get(self.url), "История проверок")

    def test_admin_get_shows_snapshot_without_calling_services(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Ещё не проверено", count=3)
        self.assertContains(self.client.get(reverse("admin:index")), self.url)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.transport.assert_not_called()

    def test_only_authorized_admins_can_read_or_run_checks(self):
        visitor = Client()
        self.assertEqual(visitor.get(self.url).status_code, 302)
        self.assertEqual(visitor.post(self.url).status_code, 302)
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        visitor.force_login(staff)
        self.assertEqual(visitor.get(self.url).status_code, 403)
        self.assertEqual(visitor.post(self.url).status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(csrf_client.post(self.url).status_code, 403)
        self.transport.assert_not_called()

    def test_successful_post_saves_status_and_separate_jacred_counts(self):
        self.assertRedirects(self.client.post(self.url), self.url)
        rows = IntegrationCheck.objects.in_bulk()
        self.assertEqual(len(rows), 3)
        for row in rows.values():
            self.assertEqual(row.status, IntegrationCheck.Status.CONNECTED)
            self.assertEqual(row.last_success_at, row.checked_at)
        jacred = rows["jacred"]
        self.assertEqual((jacred.indexer_count, jacred.indexed_tracker_count), (2, 1))
        self.assertEqual(jacred.tracker_counts, {"rutracker": 12, "anidub": 0})
        response = self.client.get(self.url)
        self.assertContains(response, "<strong>Подключено</strong>", count=3)
        self.assertNotContains(response, KEY)
        self.assertEqual(self.transport.call_count, 5)

    def test_failures_preserve_last_success_and_keep_secrets_out_of_the_response(self):
        self.client.post(self.url)
        earlier = timezone.now() - timedelta(hours=1)
        IntegrationCheck.objects.update(last_success_at=earlier)
        self.replies["/api/v1.0/conf"] = HTTPError(
            f"http://jacred.example.test/?secret={KEY}", 401, KEY, {}, BytesIO(KEY.encode()),
        )
        self.replies["shikimori.example.test"] = HTTPError(
            "https://shikimori.example.test/", 429, "", {"Retry-After": "20"}, BytesIO(),
        )
        self.replies["/echo"] = b"<html>Service is alive</html>"
        response = self.client.post(self.url, follow=True)
        self.assertContains(response, "<strong>Недоступно</strong>", count=3)
        self.assertContains(response, "JacRed отклонил ключ API")
        self.assertContains(response, "Shikimori ограничил частоту запросов")
        self.assertContains(response, "API вернул неожиданный ответ")
        self.assertNotContains(response, KEY)
        for row in IntegrationCheck.objects.all():
            self.assertEqual(row.last_success_at, earlier)
            self.assertGreater(row.checked_at, earlier)
            self.assertNotIn(KEY, row.detail)

    @override_settings(TORRSERVER_URL="", JACRED_API_KEY="")
    def test_unset_address_and_missing_jacred_key_are_not_configured(self):
        self.replies["/api/v1.0/conf"] = {"jacred": True, "configured": True, "apikey": False}
        response = self.client.post(self.url, follow=True)
        self.assertContains(response, "<strong>Не настроено</strong>", count=2)
        self.assertContains(response, "Укажите TORRSERVER_URL")
        self.assertContains(response, "Для JacRed нужен ключ")
        self.assertEqual(self.transport.call_count, 2)

    def test_stats_are_optional_and_address_changes_hide_old_result(self):
        self.replies["/stats/torrents"] = HTTPError(
            "http://jacred.example.test/stats/torrents", 403, "", {}, BytesIO(),
        )
        response = self.client.post(self.url, follow=True)
        self.assertContains(response, "Статистика трекеров недоступна")
        self.assertContains(response, "<strong>Подключено</strong>", count=3)
        with self.settings(JACRED_URL="http://second-jacred.example.test:9117"):
            response = self.client.get(self.url)
        self.assertContains(response, "Ещё не проверено", count=1)
        self.assertNotContains(response, "Статистика трекеров недоступна")
