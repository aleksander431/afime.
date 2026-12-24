from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from . import media_services, rutracker_search, tracker_session


class TrackerAdminTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "private" / "bb_session"
        self.enterContext(self.settings(RUTRACKER_SESSION_FILE=self.path, RUTRACKER_SESSION="env-example",
                                        RUTRACKER_SOLVER=True))
        self.admin = get_user_model().objects.create_superuser(username="admin")
        self.client.force_login(self.admin)
        self.page = reverse("admin:integrations")
        self.url = reverse("admin:tracker-session")
        self.fetch = self.enterContext(patch.object(media_services.opener, "open"))

    def test_solver_health_is_independent_of_search(self):
        self.fetch.return_value.__enter__.return_value.read.return_value = b'{"version":"3.5.2"}'
        self.assertContains(self.client.get(self.page), "API отвечает")
        self.fetch.side_effect = TimeoutError()
        self.assertContains(self.client.get(self.page), "API недоступен")
        with self.settings(RUTRACKER_SOLVER=False):
            self.fetch.reset_mock()
            self.client.get(self.page)
            self.fetch.assert_not_called()

    def test_secret_and_access(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.post(self.url, {"action": "save", "session": "bb_session=bad; other=value"})
        self.assertFalse(self.path.exists())
        self.client.post(self.url, {"action": "save", "session": "private-token"})
        self.assertEqual(tracker_session.current(), ("private-token", "admin"))
        self.fetch.assert_not_called()
        self.fetch.return_value.__enter__.return_value.read.return_value = b'{"version":"3.5.2"}'
        for lite in (True, False):
            with self.settings(LITE=lite):
                page = self.client.get(self.page)
                self.fetch.assert_called_with("http://flaresolverr:8191/", timeout=2)
                self.assertContains(page, "Сессия сохранена")
                self.assertNotContains(page, "private-token")
                self.assertNotContains(page, "env-example")
        self.client.force_login(get_user_model().objects.create_user(username="staff", is_staff=True))
        for action in ("save", "remove", "check"):
            self.assertEqual(self.client.post(self.url, {"action": action, "session": "wrong"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.path.read_text(), "private-token")
        self.client.post(self.url, {"action": "remove"})
        self.assertEqual(tracker_session.current(), ("env-example", "env"))

    def test_probe_bypasses_cache_and_distinguishes_timeout(self):
        page = self.fetch.return_value.__enter__.return_value
        page.read.return_value = b'<a data-topic_id="123">Movie</a>'
        rutracker_search.search("test")
        page.read.return_value = b'<input name="login_password">'
        self.client.post(self.url, {"action": "check"})
        self.assertTrue(tracker_session.status()["last"]["expired"])
        self.assertContains(self.client.get(reverse("admin:index")), "Обновите сессию")
        self.client.post(self.url, {"action": "save", "session": "changed-token"})
        self.fetch.side_effect = [
            HTTPError("test", 403, "", {"cf-mitigated": "challenge"}, BytesIO()),
            HTTPError("test", 500, "", {}, BytesIO(b"Error solving the challenge. Timeout after 30.0 seconds.")),
        ]
        self.client.post(self.url, {"action": "check"})
        last = tracker_session.status()["last"]
        self.assertFalse(last["expired"])
        self.assertIn("Cloudflare", last["message"])
        self.fetch.side_effect = None
        page.read.return_value = b'<a data-topic_id="123">Movie</a>'
        self.client.post(self.url, {"action": "check"})
        self.assertEqual(self.fetch.call_args.args[0].get_header("Cookie"), "bb_session=changed-token")
        self.assertContains(self.client.get(self.page), "Поиск доступен")
