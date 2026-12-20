from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Anime, EpisodeProgress, WatchHistory
from .test_player import FILES, MAGNET, INFO_HASH


class PlayerFeatureTests(TestCase):
    def setUp(self):
        self.viewer = get_user_model().objects.create_user(username="one")
        self.client.force_login(self.viewer)
        now = timezone.now()
        self.anime = Anime.objects.create(
            pk=12, russian="Пример", kind="tv", status="released", episodes=3,
            episodes_aired=3, synced_at=now, details_synced_at=now,
        )
        self.url = reverse("anime-watch", args=[12])
        self.sources = self.enterContext(patch("anime_tracker.player.media_services.find_catalog_releases"))
        self.sources.return_value = ([{"title": "Пример [01-03]", "link": MAGNET, "seeders": 5}], False)
        self.add = self.enterContext(patch("anime_tracker.player.media_services.add_release", return_value=INFO_HASH))
        self.status = self.enterContext(patch("anime_tracker.player.media_services.torrent_request"))
        self.status.return_value = {"hash": INFO_HASH, "file_stats": FILES}

    def test_tabs_and_private_context(self):
        first, second = [self.client.get(self.url, {"episode": n}) for n in [1, 2]]
        urls = []
        for result in (second, first):
            scope = result.context["scope"]
            self.assertContains(result, reverse("player-select") + scope)
            selected = self.client.post(reverse("player-select") + scope, {"release": next(iter(result.context["releases"]))})
            self.assertEqual(selected.url, reverse("player-files") + scope)
            self.assertEqual(self.client.get(selected.url, HTTP_X_AFIME_POLL="1").status_code, 204)
            urls.append(self.client.get(selected.url).url)
        self.assertEqual([self.client.get(url).context["viewing"]["episode"] for url in urls], [2, 1])
        other = Client()
        other.force_login(self.viewer)
        self.assertEqual(other.get(urls[0]).status_code, 404)
        self.assertEqual(Client().get("/player/").status_code, 302)

    def test_auto_launch_threshold_history_and_resume(self):
        self.client.post(reverse("playback-preference"), {"mark_on_end": "1", "mark_percent": 90, "quality": "1080p"})
        watch = self.client.post(self.url + "?episode=1", follow=True)
        token = watch.context["progress_token"]
        for sequence, position in enumerate([20, 89, 90], 1):
            self.client.post(reverse("player-progress"), {"token": token, "sequence": sequence, "position": position, "duration": 100})
            self.assertEqual(EpisodeProgress.objects.get().watched, position >= 90)
        self.assertContains(self.client.get(reverse("history")), "Пример")
        item = WatchHistory.objects.get()
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        self.assertNotContains(other.get(reverse("history")), "Пример")
        other.post(reverse("history-forget", args=[item.pk]))
        self.assertTrue(WatchHistory.objects.exists())
        self.client.post(reverse("history-forget", args=[item.pk]))
        self.assertFalse(WatchHistory.objects.exists())
        self.assertTrue(EpisodeProgress.objects.get().watched)

    def test_fragment_refreshes_header(self):
        fragment = self.client.post(reverse("episode-change", args=[12]), {"episode_action": "mark:1"}, HTTP_X_AFIME_FRAGMENT="episodes")
        self.assertContains(fragment, "data-watch-actions")
        self.assertContains(fragment, "Смотреть · серия 2")

    def test_clear_can_be_undone(self):
        self.client.post(self.url + "?episode=1", follow=True)
        self.client.post(reverse("resume-clear"))
        home = self.client.get("/")
        self.assertFalse(home.context["recent"])
        self.assertContains(home, 'name="undo"')
        self.assertContains(self.client.get(reverse("anime-detail", args=[12])), "Продолжить · серия 1")
        token, _ = self.client.session["resume_undo"]
        self.client.post(reverse("resume-clear"), {"undo": token})
        self.assertTrue(self.client.get("/").context["recent"])

    def test_wrong_season_is_not_opened(self):
        self.sources.return_value[0][0]["season_match"] = "other"
        result = self.client.post(self.url + "?episode=2")
        self.assertContains(result, "Выберите источник вручную")
        self.add.assert_not_called()

    def test_fallback_only_uses_issued_candidates(self):
        self.sources.return_value[0].append({
            "title": "Пример [01-03] 1080p", "link": "magnet:?xt=urn:btih:" + "b" * 40, "seeders": 2,
        })
        self.client.post(reverse("playback-preference"), {"quality": "1080p"})
        first = self.client.post(self.url + "?episode=1")
        self.assertIn("1080p", self.add.call_args.args[0]["title"])
        self.status.return_value = {"file_stats": [{"id": 7, "path": "bad.txt"}]}
        failed = self.client.get(first.url)
        self.assertContains(failed, "data-retry-source")
        endpoint = reverse("player-retry-source") + failed.context["scope"]
        self.assertEqual(self.client.post(endpoint, {"failed": "other"}).status_code, 404)
        self.status.return_value = {"file_stats": FILES}
        success = self.client.post(endpoint, {"failed": failed.context["failed_source"]}, follow=True)
        self.assertContains(success, "video-controls")
        self.assertEqual(self.add.call_count, 2)

    def test_metadata_poll_does_not_consume_auto_selection(self):
        url = self.client.post(self.url + "?episode=1").url
        self.status.return_value = {}
        self.assertEqual(self.client.get(url, HTTP_X_AFIME_POLL="1").status_code, 202)
        self.status.return_value = {"hash": INFO_HASH, "file_stats": FILES}
        self.assertEqual(self.client.get(url, HTTP_X_AFIME_POLL="1").status_code, 204)
        self.assertContains(self.client.get(url, follow=True), "data-auto-launch")

    def test_preferences_are_private_and_validated(self):
        endpoint = reverse("playback-preference")
        settings = {"quality": "1080p", "codec": "h265", "mark_percent": "85", "mark_on_end": "1"}
        self.assertEqual(self.client.post(endpoint, settings).status_code, 302)
        self.assertEqual(self.client.post(endpoint, {**settings, "mark_percent": "0"}).status_code, 400)
        profile = self.client.get(reverse("account")).context["playback"]
        self.assertEqual((profile.quality, profile.codec, profile.mark_percent), ("1080p", "h265", 85))
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="another"))
        self.assertEqual(other.get(reverse("account")).context["playback"].mark_percent, 100)

    def test_codec_ranking_and_manual_override(self):
        self.sources.return_value[0].append({
            "title": "Пример [01-03] HEVC", "link": "magnet:?xt=urn:btih:" + "b" * 40, "seeders": 2,
        })
        self.client.post(reverse("playback-preference"), {"codec": "h265"})
        search = self.client.get(self.url + "?episode=1")
        self.assertEqual(len(search.context["releases"]), 2)
        self.add.assert_not_called()
        self.client.post(self.url + "?episode=1")
        self.assertIn("HEVC", self.add.call_args.args[0]["title"])
