from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Anime, AnimeRating, Bookmark, ListEntry
from .shikimori import ShikimoriError


def local_anime(identifier, title, **fields):
    return Anime.objects.create(
        shikimori_id=identifier, russian=title, synced_at=timezone.now(),
        details_synced_at=timezone.now(), **fields,
    )


class LibraryTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user(username="viewer-one")
        self.other = users.create_user(username="viewer-two")
        self.client.force_login(self.owner)
        self.anime = local_anime(54492, "Монолог фармацевта", score=Decimal("8.84"),
                                 synonyms=["Записки аптекаря"], kind=Anime.Kind.TV)
        self.personal = reverse("anime-personal", args=[self.anime.pk])
        self.card = reverse("anime-detail", args=[self.anime.pk])
        self.list = reverse("my-list")
        self.source = self.enterContext(patch("anime_tracker.shikimori.query", side_effect=ShikimoriError))

    def test_personal_rows_are_private_and_skip_known_titles(self):
        genres = [{"id": 12, "name": "Драма", "kind": "genre"}]
        favorite = local_anime(101, "Любимое", genres=genres)
        planned = local_anime(102, "Планы", genres=genres)
        new = local_anime(103, "Новое", genres=genres)
        AnimeRating.objects.create(user=self.other, anime=favorite, value=9)
        ListEntry.objects.create(user=self.other, anime=planned, status="planned")
        self.assertEqual(self.client.get("/").context["personal_rows"], [("Из запланированного", [])])
        self.client.force_login(self.other)
        response = self.client.get(reverse("tv"))
        self.assertContains(response, "data-tv-start")
        self.assertEqual(response.context["personal_rows"], [
            ("Из запланированного", [planned]), ("По жанрам «Любимое»", [new]),
        ])

    def change(self, action, **values):
        return self.client.post(self.personal, {"action": action, **values})

    def listed(self, **params):
        response = self.client.get(self.list, params)
        self.assertEqual(response.status_code, 200)
        return [anime.pk for anime in response.context["page"].object_list]

    def test_owner_can_set_change_and_filter_status(self):
        response = self.client.get(self.card)
        self.assertContains(response, 'name="status"', count=6)
        self.assertContains(response, 'name="status" value="planned" aria-pressed="false"')
        for status in ("planned", "watching", "watching"):
            self.assertRedirects(self.change("status", status=status), self.card + "#my-anime")
        entry = ListEntry.objects.get(user=self.owner, anime=self.anime)
        self.assertEqual((entry.status, entry.version), ("watching", 2))
        self.assertContains(self.client.get(self.card), 'name="status" value="watching" aria-pressed="true"')
        self.assertEqual(self.listed(tab="watching", q="ЗАПИСКИ аптекаря"), [self.anime.pk])
        self.assertEqual(self.listed(tab="planned"), [])

    def test_recent_sort_and_quick_status_are_personal(self):
        from .models import EpisodeProgress, ProgressState

        second = local_anime(999, "А")
        for anime in (self.anime, second):
            ListEntry.objects.create(user=self.owner, anime=anime, status="watching")
        for user, anime in ((self.owner, self.anime), (self.other, second)):
            state = ProgressState.objects.create(user=user, anime=anime)
            EpisodeProgress.objects.create(state=state, number=1, last_played_at=timezone.now())
        response = self.client.get(self.list, {"order": "recent"})
        self.assertEqual(list(response.context["items"]), [self.anime, second])
        result = self.change("status", status="planned", back="library", next=self.list+"?order=recent")
        self.assertRedirects(result, self.list+"?order=recent", fetch_redirect_response=False)
        self.assertFalse(ListEntry.objects.filter(user=self.other).exists())

    def test_rating_and_bookmark_work_without_a_status(self):
        response = self.client.get(self.card)
        self.assertContains(response, 'name="rating"', count=10)
        self.assertContains(response, "Без оценки")
        self.change("bookmark", bookmarked="1")
        self.change("bookmark", bookmarked="1")
        self.change("rating", rating="9")
        self.change("rating", rating="9")
        self.assertFalse(ListEntry.objects.exists())
        self.assertEqual(AnimeRating.objects.get().value, 9)
        self.assertEqual(Bookmark.objects.count(), 1)
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.listed(tab="bookmarks"), [self.anime.pk])
        bookmarks = self.client.get(self.list, {"tab": "bookmarks"})
        self.assertContains(bookmarks, f'<form class="library-card-dismiss" action="{self.personal}" method="post" data-list-action="remove">')
        self.assertContains(bookmarks, 'name="bookmarked" value="0"')
        self.assertContains(bookmarks, 'aria-label="Снять закладку с «Монолог фармацевта»"')
        response = self.client.get(self.card)
        self.assertContains(response, "Рейтинг Shikimori")
        self.assertContains(response, "Моя оценка")
        self.assertContains(response, 'class="rating-star rating-star-filled"', count=9)
        self.assertContains(response, 'aria-label="Оценить на 9 из 10" aria-pressed="true"')
        self.assertContains(response, 'name="rating" value="none"')
        self.assertRedirects(self.change("bookmark", bookmarked="0", back="bookmarks"), self.list + "?tab=bookmarks")
        self.assertFalse(Bookmark.objects.exists())
        self.assertEqual(AnimeRating.objects.get().value, 9)
        self.change("rating", rating="none")
        self.assertFalse(AnimeRating.objects.exists())

    def test_inline_changes_return_only_the_updated_panel(self):
        for action, values, marker in (
            ("status", {"status": "watching"}, 'name="status" value="watching" aria-pressed="true"'),
            ("rating", {"rating": "8"}, 'aria-label="Оценить на 8 из 10" aria-pressed="true"'),
            ("bookmark", {"bookmarked": "1"}, 'aria-label="Закладка" aria-pressed="true"'),
            ("bookmark", {"bookmarked": "0"}, 'aria-label="Закладка" aria-pressed="false"'),
            ("rating", {"rating": "none"}, "Без оценки"),
        ):
            response = self.client.post(
                self.personal, {"action": action, **values}, headers={"X-Afime-Fragment": "personal"},
            )
            self.assertEqual(response.headers["X-Afime-Fragment"], "personal")
            self.assertContains(response, marker)
            self.assertNotContains(response, "<html")
            self.assertIn("no-store", response.headers["Cache-Control"])
        self.source.assert_not_called()

    def test_invalid_inline_rating_returns_errors_and_keeps_the_previous_value(self):
        self.change("rating", rating="7")
        response = self.client.post(
            self.personal, {"action": "rating", "rating": "11"}, headers={"X-Afime-Fragment": "personal"},
        )
        self.assertEqual(response.headers["X-Afime-Fragment"], "personal")
        self.assertContains(response, "errorlist", status_code=400)
        self.assertContains(response, 'aria-label="Оценить на 7 из 10" aria-pressed="true"', status_code=400)
        self.assertEqual(AnimeRating.objects.get().value, 7)

    def test_rating_post_rejects_out_of_range_fractional_or_missing_values(self):
        self.change("rating", rating="3")
        for invalid in ("0", "11", "5.5", "5.0", "", "other"):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.change("rating", rating=invalid).status_code, 400)
        self.assertEqual(self.change("rating").status_code, 400)
        self.assertEqual(AnimeRating.objects.get().value, 3)

    def test_database_requires_integer_ratings_in_range_and_unique_pairs(self):
        for invalid in (0, 11):
            with self.assertRaises(IntegrityError), transaction.atomic():
                AnimeRating.objects.create(user=self.owner, anime=self.anime, value=invalid)
        AnimeRating.objects.create(user=self.owner, anime=self.anime, value=10)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AnimeRating.objects.create(user=self.owner, anime=self.anime, value=1)

    def test_removal_requires_confirmation_and_preserves_rating_and_bookmark(self):
        self.change("bookmark", bookmarked="1")
        self.change("rating", rating="10")
        self.change("status", status="completed")
        path = reverse("list-remove", args=[self.anime.pk])
        listing = self.client.get(self.list)
        self.assertContains(listing, '<ul class="anime-grid" data-catalog-items data-list-start="0">')
        self.assertContains(listing, f'<a class="library-card-main" href="{self.card}">')
        self.assertContains(listing, '<div class="anime-card-cover">')
        self.assertContains(listing, 'aria-label="Рейтинг Shikimori 8,84"')
        self.assertContains(listing, '<span class="card-personal-status">Просмотрено</span>')
        self.assertContains(listing, f'<a class="library-card-dismiss card-dismiss" href="{path}?next=')
        self.assertContains(self.client.get(path), "Убрать из списка?")
        self.assertEqual(self.client.post(path, {}).status_code, 400)
        self.assertTrue(ListEntry.objects.filter(user=self.owner, anime=self.anime).exists())
        for _ in range(2):
            self.assertRedirects(self.client.post(path, {"confirm": "1"}), self.list)
        self.assertFalse(ListEntry.objects.exists())
        self.assertEqual(AnimeRating.objects.get().value, 10)
        self.assertTrue(Bookmark.objects.filter(user=self.owner, anime=self.anime).exists())

    def test_owner_is_taken_from_session_and_other_list_is_inaccessible(self):
        other_title = local_anime(3, "Скрытая запись")
        ListEntry.objects.create(user=self.other, anime=other_title, status="dropped")
        ListEntry.objects.create(user=self.other, anime=self.anime, status="on_hold")
        AnimeRating.objects.create(user=self.other, anime=self.anime, value=2)
        self.change("status", status="watching", user=self.other.pk)
        self.change("rating", rating="8", user=self.other.pk)

        mine = self.client.get(self.list, {"user": self.other.pk})
        self.assertContains(mine, "8 из 10")
        self.assertNotContains(mine, "Скрытая запись")
        self.assertIn("no-store", mine.headers["Cache-Control"])
        other_client = Client()
        other_client.force_login(self.other)
        other_list = other_client.get(self.list)
        self.assertContains(other_list, "Скрытая запись")
        self.assertContains(other_list, "2 из 10")
        self.assertNotContains(other_list, "8 из 10")
        self.assertContains(other_list, "На паузе")

        path = reverse("list-remove", args=[other_title.pk])
        self.assertEqual(self.client.get(path).status_code, 404)
        self.client.post(path, {"confirm": "1", "user": self.other.pk})
        self.assertTrue(ListEntry.objects.filter(user=self.other, anime=other_title).exists())

    def test_rating_sort_puts_unrated_last_and_breaks_ties_by_name_and_id(self):
        rows = [
            (self.anime, None),
            (local_anime(21, "Зета"), 5),
            (local_anime(3, "Альфа"), 5),
            (local_anime(1, "Альфа"), 5),
            (local_anime(2, "Тест"), 10),
        ]
        for anime, rating in rows:
            ListEntry.objects.create(user=self.owner, anime=anime, status="planned")
            if rating is not None:
                AnimeRating.objects.create(user=self.owner, anime=anime, value=rating)
        self.assertEqual(self.listed(order="rating_asc"), [1, 3, 21, 2, self.anime.pk])
        self.assertEqual(self.listed(order="rating_desc"), [2, 1, 3, 21, self.anime.pk])

    @patch("anime_tracker.library.PAGE_SIZE", 2)
    def test_scroll_returns_only_the_next_filtered_batch_for_the_owner(self):
        rows = (
            (1, "Сезон А", "watching", 2, 4, self.owner),
            (2, "Сезон Б", "watching", 2, 9, self.owner),
            (3, "Сезон В", "watching", 2, 6, self.owner),
            (4, "Сезон Г", "planned", 2, 10, self.owner),
            (5, "Сезон Д", "watching", 0, 10, self.owner),
            (6, "Другой тайтл", "watching", 2, 10, self.owner),
            (7, "Сезон Е", "watching", 2, 10, self.other),
        )
        for pk, title, status, aired, rating, owner in rows:
            anime = local_anime(pk, title, status="ongoing", episodes=12, episodes_aired=aired)
            ListEntry.objects.create(user=owner, anime=anime, status=status)
            AnimeRating.objects.create(user=owner, anime=anime, value=rating)

        first = self.client.get(self.list, {"tab": "watching", "q": "сезон", "order": "rating_desc", "new_episodes": "1"})
        self.assertEqual([anime.pk for anime in first.context["page"]], [2, 3])
        self.assertContains(first, 'data-catalog-more="library"')
        self.assertContains(first, "catalog-scroll.js")
        self.assertNotContains(first, "Страницы списка")

        next_url = self.list + first.context["next_page"]
        last = self.client.get(next_url, headers={"X-Afime-Fragment": "library"})
        self.assertEqual(last.headers["X-Afime-Fragment"], "library")
        self.assertIn("no-store", last.headers["Cache-Control"])
        self.assertContains(last, 'class="library-card"', count=1)
        self.assertContains(last, 'data-anime-id="1"')
        self.assertContains(last, 'name="episode_action" value="mark:1"')
        self.assertNotContains(last, "data-catalog-next")
        self.assertNotContains(last, "<h1>")
        fallback = self.client.get(next_url)
        self.assertContains(fallback, "<h1>Мой список</h1>")
        self.assertContains(fallback, 'data-anime-id="1"')
        self.source.assert_not_called()

    def test_personal_changes_are_available_with_saved_card_during_outage(self):
        Anime.objects.filter(pk=self.anime.pk).update(details_synced_at=None)
        self.change("status", status="watching")
        self.change("rating", rating="7")
        self.source.assert_not_called()
        response = self.client.get(self.card)
        self.assertContains(response, "Shikimori временно недоступен.")
        self.assertContains(response, 'aria-label="Оценить на 7 из 10" aria-pressed="true"')
        self.assertContains(self.client.get(self.list), "7 из 10")

    def test_mutations_require_login_post_and_csrf(self):
        visitor = Client()
        self.assertEqual(visitor.get(self.list).status_code, 302)
        self.assertEqual(visitor.post(self.personal, {"action": "rating", "rating": "9"}).status_code, 302)
        self.assertEqual(self.client.get(self.personal).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        response = csrf_client.post(
            self.personal, {"action": "rating", "rating": "9"}, headers={"X-Afime-Fragment": "personal"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(AnimeRating.objects.exists())
