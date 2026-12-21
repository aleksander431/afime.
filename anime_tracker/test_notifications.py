from datetime import UTC, datetime, timedelta
from io import BytesIO, StringIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import catalog, release_sync
from .models import Anime, Notification, ListEntry, NotificationPreference, SyncState
from .test_catalog import anime_row, api_response


NOW = datetime(2026, 11, 22, 12, tzinfo=UTC)
STEP = timedelta(minutes=31)


@override_settings(RELEASE_SYNC_INTERVAL_SECONDS=1800, RELEASE_SYNC_BATCH_SIZE=50)
class NotificationTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(username="series-notice-owner")
        self.other = user_model.objects.create_user(username="series-notice-other")
        self.client.force_login(self.owner)
        self.anime = Anime.objects.create(
            shikimori_id=101, russian="Тестовый онгоинг", status="ongoing",
            episodes=12, episodes_aired=2, synced_at=NOW,
        )
        self.entry = ListEntry.objects.create(user=self.owner, anime=self.anime, status="watching")
        self.api = self.enterContext(patch("anime_tracker.shikimori.opener.open"))
        self.clock = self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        cache.clear()
        self.addCleanup(cache.clear)

    def source(self, count, status="ongoing"):
        return api_response([anime_row(
            self.anime.pk, status=status, episodes=12, episodesAired=count, nextEpisodeAt=None,
        )])

    def run_worker(self, count=None, step=0):
        self.clock.return_value = NOW + STEP * step
        if count is not None:
            self.api.return_value = self.source(count)
        output = StringIO()
        call_command("sync_releases", "--once", stdout=output)
        return output.getvalue()

    def test_worker_baselines_preserves_max_and_sends_grouped_counts(self):
        self.assertIn("Обновлено тайтлов: 1", self.run_worker(6))
        self.assertFalse(Notification.objects.exists())
        for step, count in enumerate((8, 7, 8, 9), start=1):
            self.run_worker(count, step)
        self.assertEqual(list(Notification.objects.order_by("created_at").values_list(
            "first_episode", "last_episode",
        )), [(7, 8), (9, 9)])
        self.assertEqual(self.api.call_count, 5)
        self.assertIn("Обновлено тайтлов: 0", self.run_worker(9, 4))
        self.assertEqual(self.api.call_count, 5)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.episode_watermark, 9)
        self.assertContains(self.client.get(reverse("home")), "Новые серии у меня")
        inbox = self.client.get(reverse("notifications"))
        self.assertContains(inbox, "Вышли серии 7–8")
        self.assertContains(inbox, "Вышла серия 9")
        self.assertEqual(inbox.context["unread_notice_count"], 2)

    def test_joining_an_existing_title_gets_its_own_baseline(self):
        self.run_worker(6)
        other_entry = ListEntry.objects.create(user=self.other, anime=self.anime, status="planned")
        self.run_worker(8, 1)
        self.assertFalse(Notification.objects.filter(user=self.other).exists())
        other_entry.refresh_from_db()
        self.assertEqual(other_entry.episode_watermark, 8)
        self.run_worker(9, 2)
        self.assertEqual(Notification.objects.get(user=self.other).first_episode, 9)
        self.assertEqual(Notification.objects.filter(user=self.owner).count(), 2)

    def test_disabled_preference_advances_baseline_without_backlog(self):
        self.run_worker(6)
        self.client.post(reverse("notification-preference"), {})
        self.run_worker(8, 1)
        self.assertFalse(Notification.objects.exists())
        self.client.post(reverse("notification-preference"), {"new_episodes": "1"})
        self.run_worker(9, 2)
        notice = Notification.objects.get()
        self.assertEqual((notice.first_episode, notice.last_episode), (9, 9))

    def test_preview_is_private_and_does_not_mark_as_read(self):
        notice = Notification.objects.create(user=self.owner, anime=self.anime, first_episode=3, last_episode=3)
        Notification.objects.create(user=self.other, anime=self.anime, first_episode=4, last_episode=4)
        response = self.client.get(reverse("notifications"), HTTP_X_AFIME_FRAGMENT="notice-preview")
        self.assertEqual(list(response.context["notices"]), [notice])
        notice.refresh_from_db()
        self.assertIsNone(notice.read_at)

    def test_profile_saves_both_notification_switches_with_one_submit(self):
        NotificationPreference.objects.create(user=self.other)
        url = reverse("notification-preference")
        for checked, expected in (("new_episodes", (True, False)), ("sequels", (False, True))):
            result = self.client.post(url, {"topic": "all", checked: "1"}, follow=True)
            self.assertRedirects(result, reverse("account"))
            self.assertContains(result, 'role="status">Настройки уведомлений сохранены.')
            saved = NotificationPreference.objects.get(user=self.owner)
            self.assertEqual((saved.new_episodes, saved.sequels), expected)
        other = NotificationPreference.objects.get(user=self.other)
        self.assertTrue(other.new_episodes and other.sequels)

    def test_catalog_and_calendar_observations_share_deduplication_with_worker(self):
        Anime.objects.filter(pk=self.anime.pk).update(sequels_synced_at=NOW)
        self.run_worker(6)
        next_time = NOW + STEP
        catalog.publish_page([anime_row(
            self.anime.pk, status="ongoing", episodesAired=7, nextEpisodeAt=None,
        )], next_time)
        self.assertEqual(Notification.objects.get().last_episode, 7)
        self.run_worker(7, 2)
        self.clock.return_value = NOW + STEP * 3
        self.api.return_value = self.source(8)
        self.assertEqual(self.client.get(reverse("calendar")).status_code, 200)
        self.run_worker(8, 4)
        self.assertEqual(list(Notification.objects.order_by("pk").values_list(
            "last_episode", flat=True,
        )), [7, 8])

    def test_worker_can_confirm_the_final_episodes_after_a_partial_catalog_update(self):
        self.run_worker(10)
        catalog.publish_page([{"id": str(self.anime.pk), "status": "released"}], NOW + STEP)
        self.assertFalse(Notification.objects.exists())
        self.api.return_value = self.source(0, status="released")
        self.assertIn("Обновлено тайтлов: 1", self.run_worker(step=1))
        notice = Notification.objects.get()
        self.assertEqual((notice.first_episode, notice.last_episode), (11, 12))
        self.assertIn("Обновлено тайтлов: 0", self.run_worker(step=2))

    def test_rate_limit_survives_worker_reset_and_reuses_old_data(self):
        self.api.side_effect = HTTPError(
            "https://example.test/graphql", 429, "", {"Retry-After": "120"}, BytesIO(),
        )
        self.assertIn("Shikimori временно недоступен.", self.run_worker())
        self.assertEqual(SyncState.objects.get().next_attempt_at, NOW + timedelta(minutes=2))
        cache.clear()
        self.clock.return_value = NOW + timedelta(seconds=90)
        self.assertContains(self.client.get(reverse("calendar")), "Shikimori временно недоступен.")
        self.api.assert_called_once()
        self.api.side_effect = None
        self.run_worker(6, 1)
        state = SyncState.objects.get()
        self.assertIsNone(state.next_attempt_at)
        self.assertEqual(state.failures, 0)
        self.assertFalse(Notification.objects.exists())

    def test_reading_and_read_all_are_private_and_require_post(self):
        mine = Notification.objects.create(
            user=self.owner, anime=self.anime, first_episode=2, last_episode=2,
        )
        another_mine = Notification.objects.create(
            user=self.owner, anime=self.anime, first_episode=3, last_episode=3,
        )
        theirs = Notification.objects.create(
            user=self.other, anime=self.anime, first_episode=4, last_episode=6,
        )
        inbox = reverse("notifications")
        read = reverse("notification-read", args=[mine.pk])
        self.assertRedirects(Client().get(inbox), reverse("login") + "?next=" + inbox)
        self.assertNotContains(self.client.get(inbox), "Вышли серии 4–6")
        self.assertEqual(self.client.get(read).status_code, 405)
        self.assertEqual(self.client.post(reverse("notification-open", args=[theirs.pk])).status_code, 404)
        self.assertRedirects(
            self.client.post(reverse("notification-open", args=[mine.pk])),
            reverse("anime-detail", args=[self.anime.pk]) + "#my-episodes", fetch_redirect_response=False,
        )
        remaining = self.client.get(inbox)
        self.assertEqual(remaining.context["unread_notice_count"], 1)
        self.assertContains(remaining, f'href="{inbox}" aria-label="Уведомления, непрочитанных 1" title="Уведомления" aria-current="page"')
        self.assertContains(remaining, '<span class="notice-count" aria-hidden="true">1</span>', html=True)
        self.assertRedirects(self.client.post(reverse("notifications-read-all")), inbox)
        self.assertNotContains(self.client.get(inbox), 'class="notice-count"')
        another_mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertIsNotNone(another_mine.read_at)
        self.assertIsNone(theirs.read_at)

    def test_postgres_lock_prevents_concurrent_jobs(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL advisory lock")
        other = connection.copy()
        try:
            with release_sync.exclusive() as acquired:
                self.assertTrue(acquired)
                with other.cursor() as cursor:
                    cursor.execute("SELECT pg_try_advisory_lock(%s)", [release_sync.LOCK_ID])
                    self.assertFalse(cursor.fetchone()[0])
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [release_sync.LOCK_ID])
                self.assertTrue(cursor.fetchone()[0])
        finally:
            other.close()
