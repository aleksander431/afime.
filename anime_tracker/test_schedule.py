import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse

from . import shikimori
from .models import Anime, Bookmark, CalendarPreference, ListEntry, SyncState
from .schedule import TIMEZONE_COOKIE
from .test_catalog import anime_row, api_response


NOW = datetime(2026, 11, 22, 12, tzinfo=UTC)
LATE_SUNDAY = datetime(2026, 11, 22, 22, 15, tzinfo=UTC)


class ScheduleTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="calendar-owner")
        self.other = get_user_model().objects.create_user(username="calendar-other")
        self.client.force_login(self.owner)
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        self.upstream = self.enterContext(patch("anime_tracker.shikimori.opener.open"))
        self.url = reverse("calendar")

    def anime(self, pk, name, *, owner=None, **overrides):
        fields = {
            "status": Anime.Status.ONGOING, "episodes": 12, "episodes_aired": 6,
            "synced_at": NOW, "details_synced_at": NOW, "schedule_synced_at": NOW,
            "next_episode_at": LATE_SUNDAY,
        }
        anime = Anime.objects.create(shikimori_id=pk, russian=name, **(fields | overrides))
        if owner is not None:
            ListEntry.objects.create(user=owner, anime=anime, status="watching")
        return anime

    def test_default_calendar_reads_only_the_signed_in_users_list(self):
        self.assertEqual(Client().get(self.url).status_code, 302)
        self.anime(1, "Мой онгоинг", owner=self.owner)
        self.anime(2, "Чужой онгоинг", owner=self.other)
        Bookmark.objects.create(user=self.owner, anime=self.anime(3, "Только закладка"))
        response = self.client.get(self.url)
        self.assertContains(response, "Мой онгоинг")
        self.assertContains(response, "Ожидаемая серия 7")
        self.assertContains(response, "22:15")
        self.assertNotContains(response, "Чужой онгоинг")
        self.assertNotContains(response, "Только закладка")
        self.assertNotContains(self.client.get(self.url, {"week": "next"}), "Мой онгоинг")
        self.upstream.assert_not_called()

    def test_browser_timezone_and_profile_override_apply_to_week_and_card(self):
        self.anime(1, "Серия на границе недели", owner=self.owner)
        self.client.cookies[TIMEZONE_COOKIE] = "Europe/Moscow"
        self.assertNotContains(self.client.get(self.url), "Серия на границе недели")
        next_week = self.client.get(self.url, {"week": "next"})
        self.assertContains(next_week, "Серия на границе недели")
        self.assertContains(next_week, "2026-11-23T01:15:00+03:00")
        detail = self.client.get(reverse("anime-detail", args=[1]))
        self.assertContains(detail, "<strong>7 серия</strong>", html=True)
        self.assertContains(detail, 'datetime="2026-11-23T01:15:00+03:00"')
        self.assertContains(detail, "6 из 12 серий")
        result = self.client.post(reverse("calendar-timezone"), {"zone": "UTC", "user": self.other.pk})
        self.assertRedirects(result, reverse("account"))
        self.assertEqual(CalendarPreference.objects.get().user, self.owner)
        self.assertContains(self.client.get(self.url), "22:15")
        self.assertNotContains(self.client.get(self.url, {"week": "next"}), "Серия на границе недели")
        self.assertEqual(self.client.post(reverse("calendar-timezone"), {"zone": "../outside"}).status_code, 400)
        self.assertEqual(CalendarPreference.objects.get().timezone, "UTC")
        self.client.post(reverse("calendar-timezone"), {"zone": ""})
        self.assertFalse(CalendarPreference.objects.exists())
        self.assertContains(self.client.get(self.url, {"week": "next"}), "01:15")

    def test_premiere_precision_and_unconfirmed_past_time(self):
        self.anime(1, "Премьера без часов", owner=self.owner, status="anons", aired_on="2026-11-22")
        self.anime(2, "Премьера с месяцем", owner=self.owner, status="anons", aired_on="2026-12")
        self.anime(3, "Серия без даты", owner=self.owner, next_episode_at=None, episodes_aired=None)
        self.anime(4, "Срок уже прошёл", owner=self.owner, next_episode_at=NOW - timedelta(hours=2))
        response = self.client.get(self.url)
        self.assertContains(response, "Премьера без часов")
        self.assertContains(response, "Премьера с месяцем")
        self.assertContains(response, "2026-12")
        self.assertContains(response, "Дата уточняется")
        self.assertContains(response, "Серия без даты")
        self.assertContains(response, "Ждём подтверждения выхода")
        self.assertNotContains(response, ">00:00</time>")
        self.assertEqual([event.label for event in response.context["pending"] if event.anime.pk == 3], [
            "Ожидаемая серия",
        ])
        detail = self.client.get(reverse("anime-detail", args=[4]))
        self.assertContains(detail, "Ждём подтверждения выхода")
        self.assertContains(detail, "6 из 12 серий")

    def test_sync_batches_stale_titles_and_replaces_a_rescheduled_date(self):
        old_time = NOW + timedelta(hours=2)
        self.anime(11, "Перенесённая серия", owner=self.owner, next_episode_at=old_time, schedule_synced_at=None)
        self.anime(12, "Ещё один тайтл", owner=self.owner, schedule_synced_at=NOW - timedelta(hours=1))
        self.anime(13, "Не запрашивать чужой список", owner=self.other, schedule_synced_at=None)
        self.upstream.return_value = api_response([
            anime_row(11, status="ongoing", episodesAired=6, nextEpisodeAt="2026-11-24T20:30:00+03:00"),
            anime_row(12, status="ongoing", episodesAired=4, nextEpisodeAt=None),
        ])
        current = self.client.get(self.url)
        self.assertNotContains(current, "Перенесённая серия")
        self.assertContains(current, "Ещё один тайтл")
        next_week = self.client.get(self.url, {"week": "next"})
        self.assertContains(next_week, "Перенесённая серия")
        self.assertContains(next_week, "17:30")
        self.assertEqual(Anime.objects.get(pk=11).schedule_synced_at, NOW)
        self.upstream.assert_called_once()
        variables = json.loads(self.upstream.call_args.args[0].data)["variables"]
        self.assertEqual(variables, {"ids": "11,12", "limit": 2})

    def test_partial_response_and_source_failure_keep_saved_dates(self):
        anime = self.anime(
            1, "Сохранённая серия", owner=self.owner, schedule_synced_at=NOW - timedelta(hours=1),
        )
        self.upstream.return_value = api_response(
            [anime_row(1, status="ongoing", episodesAired=6, nextEpisodeAt=None)],
            errors=[["animes", 0, "nextEpisodeAt"]],
        )
        first = self.client.get(self.url)
        self.assertContains(first, "Shikimori вернул часть данных.")
        self.assertContains(first, "Сохранённая серия")
        anime.refresh_from_db()
        self.assertEqual(anime.next_episode_at, LATE_SUNDAY)
        self.assertLess(anime.schedule_synced_at, NOW)
        cache.clear()
        SyncState.objects.all().update(next_attempt_at=NOW)
        with patch("anime_tracker.shikimori.query", side_effect=shikimori.ShikimoriError) as blocked:
            for _ in range(2):
                response = self.client.get(self.url)
                self.assertContains(response, "Shikimori временно недоступен.")
                self.assertContains(response, "Последнее обновление расписания")
                self.assertContains(response, "22:15")
            blocked.assert_called_once()
