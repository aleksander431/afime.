import json

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from . import data_views
from .models import (
    Anime, AnimeRating, Bookmark, CalendarPreference, EpisodeProgress, ListEntry,
    Notification, NotificationPreference, PlaybackPreference, ProgressState, ReleaseFileMapping,
    SequelSubscription,
)


class PersonalDataTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user(username="export-owner")
        self.other = users.objects.create_user(username="export-other")
        self.anime = Anime.objects.create(pk=41, russian="Тестовый сезон", synced_at=timezone.now())
        self.client.force_login(self.owner)
        self.manage = reverse("account-data")
        self.download = reverse("account-data-download")

    def upload(self, data, client=None):
        content = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        return (client or self.client).post(self.manage, {
            "action": "preview", "backup": SimpleUploadedFile("personal.json", content),
        })

    def confirm(self, token=None, client=None):
        client = client or self.client
        return client.post(self.manage, {
            "action": "restore", "token": token or client.session[data_views.DRAFT_KEY]["token"],
        })

    def test_private_export_and_round_trip_preserve_resume(self):
        AnimeRating.objects.create(user=self.owner, anime=self.anime, value=8)
        AnimeRating.objects.create(user=self.other, anime=self.anime, value=2)
        Bookmark.objects.create(user=self.owner, anime=self.anime)
        ListEntry.objects.create(user=self.owner, anime=self.anime, status="watching")
        SequelSubscription.objects.create(user=self.owner, anime=self.anime, baseline_ready=True)
        Notification.objects.create(user=self.owner, anime=self.anime, first_episode=3, last_episode=3)
        CalendarPreference.objects.create(user=self.owner, timezone="Europe/Moscow")
        PlaybackPreference.objects.create(user=self.owner, mark_on_end=False)
        NotificationPreference.objects.create(user=self.owner, new_episodes=False)
        state = ProgressState.objects.create(user=self.owner, anime=self.anime, preferred_dub="anilibria")
        info_hash = "a" * 40
        mapping = ReleaseFileMapping.objects.create(
            state=state, number=2, info_hash=info_hash, file_index=5,
            magnet=f"magnet:?xt=urn:btih:{info_hash}&tr=https://example.invalid/private-token",
        )
        played_at = timezone.now()
        EpisodeProgress.objects.create(state=state, number=1)
        EpisodeProgress.objects.create(
            state=state, number=2, watched=False, position_seconds=31, duration_seconds=120,
            last_file=mapping, last_file_index=5, last_played_at=played_at,
        )

        self.assertContains(self.client.get(reverse("account")), self.manage)
        response = self.client.get(self.download, {"user": self.other.pk})
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotContains(response, "private-token")
        self.assertNotContains(response, self.owner.username)
        self.assertEqual(response.json()["anime"][0]["rating"], 8)
        self.assertEqual(Client().get(self.download).status_code, 302)

        target = Client()
        target.force_login(self.other)
        self.assertRedirects(self.upload(response.content, target), self.manage)
        self.assertFalse(Bookmark.objects.filter(user=self.other).exists())
        self.assertContains(target.get(self.manage), "Отметки и позиции серий — 2")
        self.assertRedirects(self.confirm(client=target), self.manage)
        self.assertEqual(AnimeRating.objects.get(user=self.other).value, 2)
        self.assertTrue(Bookmark.objects.filter(user=self.other, anime=self.anime).exists())
        self.assertEqual(ListEntry.objects.get(user=self.other, anime=self.anime).status, "watching")
        self.assertFalse(SequelSubscription.objects.get(user=self.other).baseline_ready)
        self.assertFalse(Notification.objects.filter(user=self.other).exists())
        self.assertEqual(CalendarPreference.objects.get(user=self.other).timezone, "Europe/Moscow")
        self.assertFalse(PlaybackPreference.objects.get(user=self.other).mark_on_end)
        self.assertFalse(NotificationPreference.objects.get(user=self.other).new_episodes)
        resumed = EpisodeProgress.objects.get(state__user=self.other, number=2)
        self.assertEqual((resumed.position_seconds, resumed.last_file_index, resumed.last_played_at), (31, 5, played_at))
        self.assertEqual(resumed.last_file.magnet, f"magnet:?xt=urn:btih:{info_hash}")
        self.assertEqual(resumed.state.preferred_dub, "anilibria")
        self.assertContains(target.get(reverse("home")), "Продолжить просмотр")

    def test_legacy_marks_and_new_cards_merge_without_overwriting(self):
        AnimeRating.objects.create(user=self.owner, anime=self.anime, value=9)
        PlaybackPreference.objects.create(user=self.owner, mark_on_end=False)
        state = ProgressState.objects.create(user=self.owner, anime=self.anime)
        recent = EpisodeProgress.objects.create(state=state, number=1, watched=False, position_seconds=24)
        data = {
            "version": 1,
            "anime": [
                {"id": self.anime.pk, "title": "Другое название", "watched_count": 3},
                {"id": 42, "title": "Сохранённый тайтл", "status": "planned"},
            ],
            "settings": {"mark_on_end": True},
        }
        for expected in ("Карточки аниме — 1", "Новых записей для восстановления нет."):
            with self.subTest(expected=expected):
                self.assertRedirects(self.upload(data), self.manage)
                self.assertContains(self.client.get(self.manage), expected)
                self.assertRedirects(self.confirm(), self.manage)
        self.assertEqual(Anime.objects.get(pk=42).title, "Сохранённый тайтл")
        self.assertIsNone(Anime.objects.get(pk=42).details_synced_at)
        self.anime.refresh_from_db()
        self.assertEqual(self.anime.title, "Тестовый сезон")
        self.assertEqual(AnimeRating.objects.get(user=self.owner).value, 9)
        self.assertFalse(PlaybackPreference.objects.get(user=self.owner).mark_on_end)
        recent.refresh_from_db()
        self.assertEqual((recent.watched, recent.position_seconds), (False, 24))
        self.assertEqual(list(state.episodes.filter(watched=True).order_by("number").values_list("number", flat=True)), [2, 3])
        state.refresh_from_db()
        self.assertEqual(state.version, 1)

    def test_rating_alone_and_edits_made_after_preview_are_preserved(self):
        self.assertRedirects(self.upload({"version": 2, "anime": [
            {"id": self.anime.pk, "title": self.anime.title, "status": "planned", "rating": 4},
            {"id": 43, "title": "Только оценка", "rating": 10},
        ]}), self.manage)
        entry = ListEntry.objects.create(user=self.owner, anime=self.anime, status="completed")
        self.assertRedirects(self.confirm(), self.manage)
        entry.refresh_from_db()
        self.assertEqual(entry.status, "completed")
        self.assertEqual(AnimeRating.objects.get(user=self.owner, anime_id=43).value, 10)
        self.assertFalse(ListEntry.objects.filter(anime_id=43).exists())

    def test_invalid_or_stale_previews_cannot_write_data(self):
        for payload in (
            b"not json", {"version": True, "anime": []},
            {"version": 2, "anime": [{"id": 43, "title": "Ошибка", "rating": 7.5}]},
            {"version": 2, "anime": [{"id": 43, "title": "Ошибка", "episodes": [{"number": 0}]}]},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.upload(payload).status_code, 400)
        payload = {"version": 2, "anime": [{"id": 43, "title": "Сезон", "bookmark": True}]}
        self.assertRedirects(self.upload(payload), self.manage)
        token = self.client.session[data_views.DRAFT_KEY]["token"]
        other = Client()
        other.force_login(self.other)
        self.assertEqual(self.confirm(token=token, client=other).status_code, 409)
        self.assertRedirects(self.upload(payload), self.manage)
        self.assertEqual(self.confirm(token=token).status_code, 409)
        current_token = self.client.session[data_views.DRAFT_KEY]["token"]
        self.assertRedirects(self.client.post(self.manage, {"action": "cancel", "token": current_token}), self.manage)
        self.assertEqual(self.confirm(token=current_token).status_code, 409)
        self.assertFalse(Anime.objects.filter(pk=43).exists())
