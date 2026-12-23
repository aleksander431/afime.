from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import integrations, media_services
from .models import LitePlayback, RoomInvitation
from .room_access import invite_key
from .test_player import FILES, INFO_HASH, MAGNET


@override_settings(LITE=True, LITE_SEARCH=False)
class LiteTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(RUTRACKER_SESSION_FILE=Path(folder) / "bb_session"))
        self.owner = get_user_model().objects.create_user(username="viewer")
        self.client.force_login(self.owner)
        self.add = self.enterContext(patch.object(media_services, "add_release", return_value=INFO_HASH))
        self.enterContext(patch.object(media_services, "torrent_request", return_value={"file_stats": FILES}))

    def test_pages_and_disabled_routes(self):
        for path in ("/", "/history/", "/account/", "/player/magnet/", "/tv/", "/together/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, "lite.webmanifest")
                self.assertNotContains(response, 'href="/catalog/"')
                self.assertNotContains(response, "Найти аниме")
        self.assertContains(self.client.get("/"), "Вставьте magnet-ссылку")
        self.assertEqual(self.client.get("/offline-worker.js").status_code, 200)
        self.assertRedirects(self.client.get("/player/?q=query"), "/player/magnet/")
        self.assertEqual([item.service for item in integrations.endpoints()], ["torrserver"])
        for path in ("/catalog/", "/catalog/1/", "/calendar/", "/sequels/", "/notifications/",
                     "/my-list/", "/player/select/", "/account/data/"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.add.assert_not_called()

    @override_settings(LITE_SEARCH=True)
    def test_optional_search(self):
        self.assertContains(self.client.get("/"), "Поиск раздач")
        self.assertContains(self.client.get("/player/"), "Название фильма")
        self.assertEqual([item.service for item in integrations.endpoints()], ["jacred", "torrserver"])
        self.assertEqual(self.client.get("/catalog/").status_code, 404)

    @override_settings(RUTRACKER_SESSION="example")
    @patch.object(media_services.opener, "open")
    def test_manual_rutracker(self, fetch):
        self.assertContains(self.client.get("/player/magnet/"), "Поиск на RuTracker")
        path = "/player/?source=rutracker"
        self.client.get(path)
        fetch.assert_not_called()
        response = fetch.return_value.__enter__.return_value
        response.headers.get_content_charset.return_value = "windows-1251"
        response.read.return_value = (
            '<tr><td><a data-topic_id="123">Тест <b>1080p</b></a></td>'
            '<td data-ts_text="10737418240"></td><td data-ts_text="42"></td></tr>'
            '<tr><td><a data-topic_id="456">Другой фильм</a></td></tr>'
        ).encode("cp1251")
        page = self.client.get(path + "&q=test")
        self.assertContains(page, "Тест 1080p")
        self.assertContains(page, "Размер неизвестен", count=1)
        from django.template.defaultfilters import filesizeformat
        self.assertContains(page, filesizeformat(10737418240))
        self.assertNotContains(page, "data-details-url")
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0].get_header("Cookie"), "bb_session=example")
        key = next(iter(page.context["releases"]))
        self.assertEqual(page.context["releases"][key]["seeders"], 42)
        response.read.return_value = b'{"result":{"123":{"info_hash":"' + INFO_HASH.encode() + b'"}}}'
        result = self.client.post("/player/select/" + page.context["scope"], {"release": key})
        self.assertEqual(result.status_code, 302)
        self.assertIsNone(fetch.call_args.args[0].get_header("Cookie"))
        self.assertEqual(self.add.call_args.args[0]["link"], "magnet:?xt=urn:btih:" + INFO_HASH)
        response.read.return_value = b'<input name="login_password">'
        self.assertContains(self.client.get(path + "&q=test"), "требует входа")

    @patch.object(media_services.opener, "open")
    def test_tracker_diagnostics(self, fetch):
        from io import BytesIO
        from urllib.error import HTTPError

        path = "/player/?source=rutracker&q=test"
        body = b"<title>Just a moment...</title>"
        response = fetch.return_value.__enter__.return_value
        response.read.return_value = body
        page = self.client.get(path + "%26film")
        self.assertContains(page, "Cloudflare")
        self.assertContains(page, "https://rutracker.org/forum/tracker.php?nm=test%26film")
        room = self.client.post("/together/search/", {"q": "Better call saul"})
        self.assertContains(room, "https://rutracker.org/forum/tracker.php?nm=Better+call+saul")
        response.read.return_value = b"<html>unexpected</html>"
        self.assertContains(self.client.get(path), "формат страницы")
        for status, data, expected in ((403, body, "Cloudflare"), (403, b"", "HTTP 403"),
                                       (429, b"", "HTTP 429"), (401, b"", "требует входа")):
            fetch.side_effect = HTTPError(path, status, "", {}, BytesIO(data))
            self.assertContains(self.client.post("/together/search/", {"q": "test"}), expected)

    @patch("anime_tracker.rutracker_search.resolve")
    @patch("anime_tracker.rutracker_search.search")
    def test_room_search_full_and_lite(self, search, resolve):
        search.return_value = [{"title": "Фильм", "direct_topic": "123", "size_bytes": 1024, "seeders": 4}]
        resolve.return_value = {"title": "Фильм", "link": MAGNET}
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        for lite in (True, False):
            with self.settings(LITE=lite):
                self.assertContains(self.client.get("/together/"), "Поиск на RuTracker")
                self.assertContains(self.client.get("/player/magnet/"), "Поиск на RuTracker")
                response = self.client.post("/together/search/", {"q": "Фильм"})
                self.assertContains(response, "Фильм")
                self.assertContains(response, "Раздающих: 4")
                ticket = response.context["rows"][0]["ticket"]
                other.post("/together/prepare/", {"ticket": ticket})
                resolve.assert_not_called()
                self.client.post("/together/prepare/", {"ticket": ticket})
                resolve.assert_called_once()
                resolve.reset_mock()
                self.assertIn("watch_room_candidate", self.client.session)

    def test_room_guest_and_revocation(self):
        invitations = reverse("room-invitations")
        self.client.post(invitations, {"minutes": 60})
        invite = RoomInvitation.objects.get()
        guest = Client()
        page = guest.get(reverse("room-join", args=[invite_key(invite)])).url
        self.assertContains(guest.get(page), "Гостевой просмотр")
        self.assertEqual(guest.get("/history/").status_code, 302)
        self.client.post(invitations, {"revoke": invite.pk})
        self.assertEqual(guest.get(page).status_code, 410)

    def test_history_is_per_file_and_per_owner(self):
        url = reverse("player-magnet") + "?ctx=new"
        picker = self.client.post(url, {"magnet": MAGNET}, follow=True)
        ctx = picker.request["QUERY_STRING"]
        self.assertTrue(ctx.startswith("ctx="))
        first = self.client.get("/player/watch/1/?" + ctx)
        second = self.client.get("/player/watch/4/?" + ctx)
        self.assertContains(second, "data-cast-source")
        body = dict(token=first.context["magnet_progress_token"], position=75, duration=1200, sequence=1)
        endpoint = reverse("player-magnet-progress")
        self.assertEqual(self.client.post(endpoint, body).status_code, 204)
        row = LitePlayback.objects.get(file_index=1)
        self.assertContains(self.client.get("/"), "1:15")
        self.assertEqual(LitePlayback.objects.count(), 2)
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        self.assertNotContains(other.get("/history/"), row.file_name)
        self.assertEqual(other.post(url, {"resume": row.pk}).status_code, 404)
        self.assertEqual(other.post(endpoint, body).status_code, 404)
        delete = reverse("history-forget", args=[row.pk])
        other.post(delete)
        watch = self.client.post(url, {"resume": row.pk}, follow=True)
        self.assertEqual(watch.context["resume_at"], 75)
        self.client.post(endpoint, dict(body, position=99, sequence=2))
        row.refresh_from_db()
        self.assertEqual(row.position_seconds, 75)
        self.client.post(endpoint, dict(body, token=watch.context["magnet_progress_token"],
                                       position=1200, ended="1"))
        self.assertNotContains(self.client.get("/"), row.file_name)
        self.assertContains(self.client.get("/history/"), "Просмотрено")
        self.client.post(delete)
        self.assertFalse(LitePlayback.objects.filter(pk=row.pk).exists())
