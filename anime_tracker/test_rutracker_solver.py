import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from . import rutracker_search as tracker
from .media_services import MediaServiceError


HTML = '<tr><td><a data-topic_id="123">Остров ветров</a></td><td data-ts_text="123456"></td></tr>'


def blocked():
    return HTTPError("https://rutracker.org/", 403, "", {"cf-mitigated": "challenge"}, BytesIO())


@override_settings(RUTRACKER_SOLVER=True, RUTRACKER_SESSION="example")
class BrowserSearchTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(RUTRACKER_SESSION_FILE=Path(folder) / "bb_session"))
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(get_user_model().objects.create_user(username="viewer"))
        self.open = self.enterContext(patch.object(tracker.media.opener, "open"))
        self.url = tracker.search_url("Остров & 1")
        self.solution = {"status": 200, "url": self.url, "response": HTML}

    def response(self, solution):
        return BytesIO(json.dumps({"status": "ok", "solution": solution}).encode())

    def test_shared_results_full_and_lite(self):
        for lite in (True, False):
            with self.settings(LITE=lite, LITE_SEARCH=False):
                cache.clear()
                self.open.reset_mock()
                self.open.side_effect = [blocked(), self.response(self.solution)]
                player = self.client.get("/player/", {"source": "rutracker", "q": "Остров & 1"})
                self.assertContains(player, "Остров ветров")
                request = self.open.call_args.args[0]
                self.assertEqual(request.full_url, tracker.SOLVER_URL)
                payload = json.loads(request.data)
                self.assertNotIn("session", payload)
                self.assertEqual(payload["url"], self.url)
                self.assertEqual(payload["cookies"][0]["domain"], "rutracker.org")
                room = self.client.post("/together/search/", {"q": "Остров & 1"})
                self.assertContains(room, "Остров ветров")
                self.assertEqual(self.open.call_count, 2)
                self.assertNotContains(room, "example")
                cache.clear()
                self.open.side_effect = [blocked(), self.response(self.solution)]
                self.assertContains(self.client.post("/together/search/", {"q": "Остров & 1"}), "Остров ветров")

    def test_direct_and_cache_lifetime(self):
        self.open.return_value.__enter__.return_value.read.return_value = HTML.encode("cp1251")
        with patch.object(cache, "set", wraps=cache.set) as save:
            self.assertEqual(tracker.search("test")[0]["size_bytes"], 123456)
            self.assertEqual(save.call_args.kwargs["timeout"], 600)
        self.open.assert_called_once()
        with tracker.search_slot:
            self.assertTrue(tracker.search("test"))
            with self.assertRaisesRegex(MediaServiceError, "Уже идёт"):
                tracker.search("different")

    def test_failed_browser_is_not_cached(self):
        for overrides in ({"url": "https://example.com/"}, {"status": 403},
                          {"url": tracker.search_url("another")}, {"response": "<title>Just a moment...</title>"},
                          {"url": "https://rutracker.org/forum/login.php"}):
            self.open.side_effect = [blocked(), self.response({**self.solution, **overrides})]
            with self.assertRaises(MediaServiceError):
                tracker.search("Остров & 1")
        self.open.side_effect = [blocked(), TimeoutError()]
        self.assertContains(self.client.post("/together/search/", {"q": "Остров & 1"}), "Открыть поиск на RuTracker")

    def test_no_retry_on_rate_limit(self):
        self.open.side_effect = HTTPError(self.url, 429, "", {}, BytesIO())
        with self.assertRaisesRegex(MediaServiceError, "429"):
            tracker.search("test")
        self.open.assert_called_once()
