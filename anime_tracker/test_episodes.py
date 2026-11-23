from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Anime, AnimeRating, Bookmark, EpisodeProgress, ListEntry, ProgressState


class EpisodeTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="series-owner")
        self.other = get_user_model().objects.create_user(username="series-other")
        self.client.force_login(self.owner)
        self.anime = Anime.objects.create(
            shikimori_id=10, russian="История", status="ongoing", episodes=12, episodes_aired=8,
            synced_at=timezone.now(), details_synced_at=timezone.now(),
        )
        self.detail = reverse("anime-detail", args=[self.anime.pk])
        self.change = reverse("episode-change", args=[self.anime.pk])
        self.list = reverse("my-list")
        self.source = self.enterContext(patch("anime_tracker.shikimori.query"))

    def edit(self, operation, number, **data):
        return self.client.post(
            self.change, {"operation": operation, "number": number, **data},
            headers={"X-Afime-Fragment": "episodes"},
        )

    def marked(self, user=None):
        return list(EpisodeProgress.objects.filter(
            state__user=user or self.owner, state__anime=self.anime, watched=True,
        ).order_by("number").values_list("number", flat=True))

    def test_gap_next_button_marks_a_specific_episode_and_offers_undo(self):
        ListEntry.objects.create(user=self.owner, anime=self.anime, status="watching")
        self.assertEqual(self.edit("through", 5, version=0).status_code, 200)
        self.assertEqual(self.edit("mark", 7).status_code, 200)
        self.assertContains(self.client.get(self.list, {"new_episodes": "1"}), "Следующая серия: 6")
        for _ in range(2):
            self.assertRedirects(self.client.post(self.change, {"episode_action": "mark:6", "back": "list"}), self.list)
        self.assertEqual(self.marked(), list(range(1, 8)))
        response = self.client.get(self.list)
        self.assertContains(response, "Следующая серия: 8")
        self.assertContains(response, "Отменить отметку")
        self.client.post(self.change, {"episode_action": "clear:6", "back": "list"})
        self.assertContains(self.client.get(self.list), "Следующая серия: 6")
        self.assertEqual(self.marked(), [1, 2, 3, 4, 5, 7])
        self.source.assert_not_called()

    def test_bulk_marks_detect_conflict_and_keep_existing_episodes(self):
        first = self.edit("mark", 4)
        self.assertEqual(first.headers["X-Afime-Fragment"], "episodes")
        self.assertContains(first, "Просмотрено: 1")
        duplicate = self.edit("mark", 4)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(ProgressState.objects.get().version, 1)
        result = self.edit("through", 5, version=0)
        self.assertContains(result, "Отметки уже изменились", status_code=409)
        self.assertEqual(self.marked(), [4])
        self.edit("through", 2, version=1)
        self.assertEqual(self.marked(), [1, 2, 4])

    def test_unknown_count_accepts_manual_marks_and_movies_have_one_episode(self):
        self.anime.episodes = self.anime.episodes_aired = 0
        self.anime.save(update_fields=["episodes", "episodes_aired"])
        self.assertContains(self.client.get(self.detail), "Номер серии")
        self.assertEqual(self.edit("mark", 24).status_code, 200)
        self.anime.kind = Anime.Kind.MOVIE
        self.anime.save(update_fields=["kind"])
        self.assertEqual(self.edit("mark", 2).status_code, 400)
        self.assertEqual(self.edit("mark", 1).status_code, 200)
        self.assertEqual(self.marked(), [1, 24])

    def test_released_anime_offers_completion_and_rewatch_can_clear_marks(self):
        self.anime.status, self.anime.episodes, self.anime.episodes_aired = "released", 2, 2
        self.anime.save(update_fields=["status", "episodes", "episodes_aired"])
        self.assertContains(self.edit("through", 2, version=0), "Отметить аниме как «Просмотрено»")
        entry = ListEntry.objects.create(user=self.owner, anime=self.anime, status="rewatching")
        restart = reverse("episode-restart", args=[self.anime.pk])
        self.assertContains(self.client.get(restart), "Начать пересмотр с первой серии?")
        self.assertEqual(self.client.post(restart).status_code, 400)
        self.assertEqual(self.marked(), [1, 2])
        self.assertEqual(self.client.post(restart, {"confirm": "1"}).status_code, 302)
        self.assertEqual(self.marked(), [])
        entry.refresh_from_db()
        self.assertEqual(entry.status, "rewatching")

    def test_list_removal_clears_only_current_owners_marks_and_preserves_rating(self):
        ListEntry.objects.create(user=self.owner, anime=self.anime, status="watching")
        AnimeRating.objects.create(user=self.owner, anime=self.anime, value=8)
        Bookmark.objects.create(user=self.owner, anime=self.anime)
        self.edit("mark", 6, user=self.other.pk)
        other = Client()
        other.force_login(self.other)
        other.post(self.change, {"episode_action": "mark:7"})
        self.assertEqual(self.marked(), [6])
        self.assertEqual(self.marked(self.other), [7])
        self.client.post(reverse("list-remove", args=[self.anime.pk]), {"confirm": "1"})
        self.assertEqual(self.marked(), [])
        self.assertEqual(self.marked(self.other), [7])
        self.assertEqual(AnimeRating.objects.get(user=self.owner).value, 8)
        self.assertTrue(Bookmark.objects.filter(user=self.owner).exists())
        self.assertEqual(Client().post(self.change, {"episode_action": "mark:2"}).status_code, 302)
