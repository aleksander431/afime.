import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .catalog import PAGE_SIZE, SUGGEST_LIMIT
from .models import (
    Anime, AnimeRating, AnimeRelation, CalendarPreference, CatalogPage, EpisodeProgress, ListEntry, ProgressState,
    ReleaseFileMapping,
)


GENRE = {"id": "8", "name": "Drama", "russian": "Драма", "kind": "genre"}


def anime_row(identifier=54492, **fields):
    return {
        "id": str(identifier),
        "name": "Kusuriya no Hitorigoto",
        "russian": "Монолог фармацевта",
        "english": "The Apothecary Diaries",
        "status": "released",
        "kind": "tv",
        "episodes": 24,
        "episodesAired": 24,
        "airedOn": {"year": 2023, "month": 10, "day": 22},
        "score": 8.84,
        **fields,
    }


def api_response(rows, *, errors=None, **result):
    data = {"data": {"animes": rows, "genres": [GENRE], **result}}
    if errors is not None:
        data["errors"] = [{"message": "Partial data", "path": path} for path in errors]
    return BytesIO(json.dumps(data).encode())


class CatalogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(username="catalog-reader")
        self.client.force_login(self.user)
        self.api = self.enterContext(patch("anime_tracker.shikimori.opener.open"))

    def test_genre_intersection_exclusions_and_paging(self):
        comedy = {**GENRE, "id": "9", "russian": "Комедия"}
        action = {**GENRE, "id": "10", "russian": "Боевик"}
        self.api.return_value = api_response([], genres=[GENRE, comedy, action])
        self.client.get(reverse("catalog"))
        self.api.return_value = api_response([
            anime_row(1, genres=[GENRE, comedy]),
            anime_row(2, genres=[GENRE, comedy, action]),
            *[anime_row(i, genres=[GENRE]) for i in range(3, PAGE_SIZE + 1)],
        ])
        response = self.client.get(reverse("catalog"), {"include": [8, 9], "exclude": 10})
        self.assertEqual(self.request_variables()["genre"], "8")
        self.assertEqual([a.pk for a in response.context["listing"].animes], [1])
        self.assertIn("include=8&include=9&exclude=10", response.context["next_page"])
        self.assertContains(response, 'data-plan="1"')
        conflict = self.client.get(reverse("catalog"), {"include": 8, "exclude": 8})
        self.assertContains(conflict, "Один и тот же жанр нельзя выбрать и исключить")
        self.assertEqual(self.api.call_count, 2)

    def test_plan_is_personal_post_only_and_preserves_existing_status(self):
        self.api.return_value = api_response([anime_row()])
        self.client.get(reverse("catalog"))
        url = reverse("plan", args=[54492])
        other = get_user_model().objects.create_user(username="other-reader")
        ListEntry.objects.create(user=other, anime_id=54492, status="watching")
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url, HTTP_X_AFIME_FRAGMENT="plan")
        self.assertEqual(response.json(), {"status": "Запланировано"})
        self.assertEqual(ListEntry.objects.get(user=self.user).status, "planned")
        self.client.force_login(other)
        self.client.post(url)
        self.assertEqual(ListEntry.objects.get(user=other).status, "watching")
        self.assertNotContains(self.client.get(reverse("catalog")), 'data-plan="54492"')

    def request_variables(self):
        return json.loads(self.api.call_args.args[0].data)["variables"]

    def test_search_suggestions_are_limited_cached_and_link_to_title_cards(self):
        url = reverse("catalog-suggestions")
        self.assertEqual(Client().get(url, {"q": "Монолог"}).status_code, 302)
        self.assertEqual(self.client.get(url, {"q": "М"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"q": "x" * 151}).status_code, 400)
        self.api.assert_not_called()

        rows = [anime_row(identifier=pk) for pk in range(1, SUGGEST_LIMIT + 3)]
        rows[0]["poster"] = {"mainUrl": "https://example.test/poster.webp"}
        self.api.return_value = api_response([rows[0], *rows])
        result = self.client.get(url, {"q": "  Монолог   фармацевта "})
        self.assertEqual(result.headers["X-Afime-Fragment"], "search")
        self.assertContains(result, 'role="option"', count=SUGGEST_LIMIT)
        self.assertContains(result, 'src="https://example.test/poster.webp"')
        self.assertContains(result, reverse("anime-detail", args=[1]))
        self.assertContains(result, "Сериал · 2023")
        self.assertNotContains(result, "Каталог аниме")
        self.assertEqual(self.request_variables(), {"search": "Монолог фармацевта", "limit": SUGGEST_LIMIT})
        self.assertContains(self.client.get(url, {"q": "монолог фармацевта"}), "Монолог фармацевта")
        self.api.assert_called_once()
        self.assertFalse(Anime.objects.exists())

    def test_search_suggestions_use_saved_titles_when_shikimori_is_unavailable(self):
        saved = Anime.objects.create(
            pk=101, russian="Записки аптекаря", synonyms=["Apothecary Notes"], synced_at=timezone.now(),
        )
        self.api.side_effect = HTTPError("https://example.test/api", 500, "", {}, BytesIO())
        url = reverse("catalog-suggestions")
        result = self.client.get(url, {"q": "Apothecary Notes"})
        self.assertContains(result, saved.title)
        self.assertContains(result, "Показаны доступные совпадения.")
        self.api.side_effect = None
        self.api.return_value = api_response([])
        self.assertContains(self.client.get(url, {"q": "Другое название"}), "Ничего не найдено.")

    def test_browse_starts_with_ongoing_and_uses_saved_page(self):
        url = reverse("catalog")
        self.api.return_value = api_response([anime_row(status="ongoing", episodesAired=8)])
        first = self.client.get(url)
        self.assertContains(first, "8 из 24 серий")
        self.assertContains(first, "Онгоинг")
        self.assertContains(first, "Драма")
        self.assertEqual(self.request_variables()["status"], "ongoing")
        self.assertEqual(self.api.call_args.args[0].headers["User-agent"], "afime/0.1")
        self.assertContains(self.client.get(url), "Монолог фармацевта")
        self.api.assert_called_once()

    def test_filters_and_load_more_send_validated_graphql_variables(self):
        filters = {
            "q": "The Apothecary Diaries", "kind": "tv", "genre": "8",
            "season": "fall", "year": "2023", "order": "ranked", "page": 2,
        }
        self.api.return_value = api_response([anime_row(identifier=index) for index in range(1, PAGE_SIZE + 1)])
        response = self.client.get(reverse("catalog"), filters)
        self.assertContains(response, "Загрузить ещё")
        self.assertNotContains(response, "Страница 2")
        self.assertContains(response, "page=3")
        self.assertEqual(self.request_variables(), {
            "search": "The Apothecary Diaries", "kind": "tv", "status": None, "genre": "8",
            "season": "fall_2023", "order": "ranked", "page": 2, "limit": PAGE_SIZE, "includeGenres": True,
        })
        self.api.reset_mock()
        self.assertContains(self.client.get(reverse("catalog"), {"season": "winter"}), "Укажи год")
        self.api.assert_not_called()

    def test_scroll_load_returns_only_the_filtered_batch_and_can_retry_an_outage(self):
        url = reverse("catalog")
        header = {"HTTP_X_AFIME_FRAGMENT": "catalog"}
        self.api.side_effect = [
            api_response([anime_row(identifier=index) for index in range(1, PAGE_SIZE + 1)]),
            HTTPError("https://example.test", 500, "", {}, BytesIO()),
            api_response([anime_row(identifier=25, russian="Последний тайтл")]),
        ]
        filters = {"status": "all", "kind": "tv", "genre": 8, "order": "ranked"}
        first = self.client.get(url, filters)
        self.assertContains(first, "data-catalog-next")
        next_url = url + first.context["next_page"]

        failed = self.client.get(next_url, **header)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.headers["X-Afime-Fragment"], "catalog")

        last = self.client.get(next_url, **header)
        self.assertEqual(last.headers["X-Afime-Fragment"], "catalog")
        self.assertContains(last, 'data-anime-id="25"')
        self.assertContains(last, "Последний тайтл")
        self.assertNotContains(last, "catalog-filters")
        self.assertNotContains(last, "data-catalog-next")
        self.assertEqual(self.request_variables(), {
            "search": None, "kind": "tv", "status": None, "genre": "8",
            "season": None, "order": "ranked", "page": 2, "limit": PAGE_SIZE, "includeGenres": False,
        })

    def test_catalog_poster_shows_only_the_viewers_list_status(self):
        other = get_user_model().objects.create_user(username="other-catalog-reader")
        for identifier, owner, status in [(1, self.user, "watching"), (2, other, "completed")]:
            anime = Anime.objects.create(pk=identifier, synced_at=timezone.now())
            ListEntry.objects.create(user=owner, anime=anime, status=status)
        self.api.return_value = api_response([
            anime_row(1, russian="Первый тайтл", status="ongoing"),
            anime_row(2, russian="Второй тайтл", status="ongoing"),
        ])
        response = self.client.get(reverse("catalog"))
        self.assertContains(response, '<span class="card-personal-status">Смотрю</span>', html=True)
        self.assertNotContains(response, '<span class="card-personal-status">Просмотрено</span>', html=True)

    def test_announcements_put_known_dates_first_without_inventing_parts(self):
        self.api.side_effect = [
            api_response([
                anime_row(identifier=1, status="anons", russian="Без даты", airedOn=None),
                anime_row(identifier=2, status="anons", russian="Год премьеры", airedOn={"year": 2027}),
            ]),
            api_response([anime_row(identifier=2, status="anons", russian="Год премьеры", airedOn={"year": 2027})]),
        ]
        url = reverse("catalog")
        response = self.client.get(url, {"status": "anons"})
        content = response.content.decode()
        self.assertLess(content.index("Год премьеры"), content.index("Без даты"))
        self.assertContains(response, "Дата уточняется")
        self.assertEqual(Anime.objects.get(pk=2).aired_on, "2027")
        self.assertEqual(self.request_variables()["order"], "aired_on")
        self.assertNotContains(self.client.get(url, {"status": "anons", "dated": "on"}), "Без даты")
        self.assertEqual(self.request_variables()["season"], "1900_2100")

    def test_detail_saves_relations_and_offers_the_synonym_to_player(self):
        self.api.side_effect = [api_response([anime_row(
            synonyms=["Записки аптекаря"],
            description="Описание аниме.", duration=24, studios=[{"name": "Example Studio"}],
            screenshots=[{"originalUrl": "javascript:alert(1)"}, {"originalUrl": "https://example.test/banner.jpg"}],
            releasedOn={"year": 2024, "month": 3},
            poster={"mainUrl": "javascript:alert(1)"},
            nextEpisodeAt="2099-01-02T01:00:00+09:00",
            genres=[GENRE],
            related=[{
                "relationKind": "sequel", "relationText": "Продолжение",
                "anime": {"id": "58514", "russian": "Монолог фармацевта 2"},
            }],
        )]), api_response([anime_row(
            identifier=58514, russian="Монолог фармацевта 2",
            poster={"mainUrl": "https://example.test/sequel.webp"}, score=8.92,
        )])]
        response = self.client.get(reverse("anime-detail", args=[54492]))
        self.assertContains(response, "Записки аптекаря")
        self.assertContains(response, "Example Studio")
        self.assertContains(response, "24 мин")
        self.assertContains(response, "https://example.test/banner.jpg")
        self.assertContains(response, reverse("anime-watch", args=[54492]))
        self.assertContains(response, reverse("anime-detail", args=[58514]))
        self.assertContains(response, 'class="related-cards"')
        self.assertContains(response, 'class="card-relation">Продолжение')
        self.assertContains(response, "https://example.test/sequel.webp")
        self.assertContains(response, 'class="card-score"')
        html = response.content.decode()
        self.assertLess(html.index('id="anime-overview"'), html.index('id="anime-relations"'))
        self.assertEqual(self.request_variables(), {"ids": "58514", "limit": 1})
        self.assertContains(response, "2024-03")
        self.assertNotContains(response, "javascript:")
        row = Anime.objects.get(pk=54492)
        self.assertEqual(row.next_episode_at.isoformat(), "2099-01-01T16:00:00+00:00")
        self.assertEqual(AnimeRelation.objects.get().kind, "sequel")

        self.api.reset_mock()
        self.assertContains(self.client.get(reverse("anime-detail", args=[54492])), "https://example.test/sequel.webp")
        self.api.assert_not_called()

    def test_detail_offers_the_owners_latest_unfinished_episode(self):
        now = timezone.now()
        anime = Anime.objects.create(pk=54492, kind=Anime.Kind.TV, synced_at=now, details_synced_at=now)
        foreign_user = get_user_model().objects.create_user(username="other-viewer")
        own_state = ProgressState.objects.create(user=self.user, anime=anime)
        foreign_state = ProgressState.objects.create(user=foreign_user, anime=anime)

        def record(state, number, last_played_at):
            mapping = ReleaseFileMapping.objects.create(state=state, number=number, info_hash="a" * 40, file_index=1)
            return EpisodeProgress.objects.create(
                state=state, number=number, last_played_at=last_played_at, last_file=mapping,
                position_seconds=120, watched=False, playback_run=1,
            )

        older = record(own_state, 1, now - timedelta(days=1))
        newest = record(own_state, 6, now)
        foreign = record(foreign_state, 9, now + timedelta(seconds=1))
        url = reverse("anime-detail", args=[anime.pk])
        response = self.client.get(url)
        self.assertContains(response, "Продолжить · серия 6")
        self.assertContains(response, reverse("player-resume", args=[newest.pk]))
        self.assertContains(response, reverse("anime-watch", args=[anime.pk]) + "?episode=6")
        self.assertNotContains(response, reverse("player-resume", args=[older.pk]))
        self.assertNotContains(response, reverse("player-resume", args=[foreign.pk]))

        own_state.resume_hidden_through_run = 1
        own_state.save(update_fields=["resume_hidden_through_run"])
        self.assertContains(self.client.get(url), "Продолжить · серия 6")

    def test_cached_details_batch_related_cards_and_show_placeholder_for_missing_anime(self):
        now = timezone.now()
        source = Anime.objects.create(pk=54492, russian="Монолог фармацевта", synced_at=now, details_synced_at=now)
        AnimeRelation.objects.bulk_create([
            AnimeRelation(source=source, related_id=58514, title="Монолог фармацевта 2", kind="sequel"),
            AnimeRelation(source=source, related_id=56975, title="Монолог Маомао", kind="other", label="Прочее"),
        ])
        self.api.return_value = api_response([anime_row(
            identifier=58514, russian="Монолог фармацевта 2",
            poster={"mainUrl": "https://example.test/sequel.webp"},
        )])
        url = reverse("anime-detail", args=[source.pk])
        response = self.client.get(url)
        self.assertContains(response, "https://example.test/sequel.webp")
        self.assertContains(response, reverse("anime-detail", args=[56975]))
        self.assertContains(response, "Монолог Маомао")
        self.assertContains(response, "Постер недоступен", count=2)
        self.api.assert_called_once()
        self.assertEqual(self.request_variables(), {"ids": "56975,58514", "limit": 2})
        self.assertContains(self.client.get(url), "https://example.test/sequel.webp")
        self.api.assert_called_once()

    def test_card_suggestions_are_personal_and_do_not_duplicate_related_titles(self):
        now = timezone.now()
        def title(pk, genre):
            return Anime.objects.create(
                pk=pk, name=f"Anime {pk}", synced_at=now, details_synced_at=now, score=9,
                poster_url=f"https://example.test/{pk}.jpg", genres=[{**GENRE, "id": genre}],
            )

        current = title(1, 8)
        similar = title(2, 8)
        sequel = title(3, 8)
        AnimeRelation.objects.create(source=current, related_id=sequel.pk, kind="sequel", title=sequel.name)
        favorite = title(4, 9)
        recommendation = title(5, 9)
        AnimeRating.objects.create(user=self.user, anime=favorite, value=9)
        ListEntry.objects.create(user=self.user, anime=title(6, 9), status="watching")
        url = reverse("anime-detail", args=[current.pk])
        response = self.client.get(url)
        self.assertEqual(response.context["similar"], [similar])
        self.assertEqual(response.context["recommended"], [recommendation])
        self.client.force_login(get_user_model().objects.create_user(username="another-viewer"))
        self.assertNotContains(self.client.get(url), 'id="recommended"')
        self.api.assert_not_called()

    def test_detail_shows_genre_tags_and_the_next_episode_in_the_profile_timezone(self):
        CalendarPreference.objects.create(user=self.user, timezone="Asia/Tokyo")
        self.api.return_value = api_response([anime_row(
            status="ongoing", episodesAired=8, nextEpisodeAt="2099-01-01T23:30:00Z",
            genres=[GENRE, {"id": "101", "name": "Medicine", "russian": "Медицина", "kind": "theme"}],
        )])
        url = reverse("anime-detail", args=[54492])
        response = self.client.get(url)
        self.assertContains(response, 'href="/catalog/?status=all&amp;genre=8">Драма</a>')
        self.assertContains(response, '<span class="detail-tag"># Медицина</span>', html=True)
        self.assertContains(response, 'class="detail-schedule-episode"', count=1)
        self.assertContains(response, "<strong>9 серия</strong>", html=True)
        self.assertContains(response, 'datetime="2099-01-02T08:30:00+09:00"')
        self.assertContains(response, "08:30</time>")

        Anime.objects.filter(pk=54492).update(next_episode_at=timezone.now() - timedelta(days=1))
        waiting = self.client.get(url)
        self.assertContains(waiting, "Ждём подтверждения выхода")
        self.assertContains(waiting, "<strong>9 серия</strong>", html=True)

        Anime.objects.filter(pk=54492).update(next_episode_at=None)
        self.assertContains(self.client.get(url), "Дата уточняется")
        self.api.assert_called_once()

    def test_rate_limit_keeps_the_last_page_and_throttles_retries(self):
        url = reverse("catalog")
        self.api.return_value = api_response([anime_row()])
        self.assertContains(self.client.get(url), "Монолог фармацевта")
        CatalogPage.objects.update(fetched_at=timezone.now() - timedelta(hours=3))
        self.api.reset_mock()
        self.api.side_effect = HTTPError("https://example.test", 429, "", {"Retry-After": "45"}, BytesIO())
        for _ in range(2):
            response = self.client.get(url)
            self.assertContains(response, "Монолог фармацевта")
            self.assertContains(response, "Сохранённая выдача")
        self.api.assert_called_once()
        response = self.client.get(url, {"q": "Новое название"})
        self.assertContains(response, "Повторить запрос", status_code=503)

    def test_partial_update_keeps_old_poster_and_relation(self):
        url = reverse("anime-detail", args=[54492])
        anime = Anime.objects.create(
            shikimori_id=54492, russian="Старое название", synced_at=timezone.now() - timedelta(hours=3),
            poster_url="https://example.test/old.webp",
        )
        AnimeRelation.objects.create(source=anime, related_id=58514, title="Продолжение", kind="sequel")
        self.api.return_value = api_response(
            [anime_row(poster=None, related=None)], errors=[["animes", 0, "poster"], ["animes", 0, "related"]],
        )
        response = self.client.get(url)
        self.assertContains(response, "Shikimori вернул часть данных.")
        self.assertContains(response, "https://example.test/old.webp")
        anime.refresh_from_db()
        self.assertEqual(anime.title, "Монолог фармацевта")
        self.assertIsNone(anime.details_synced_at)
        self.assertEqual(anime.relations.count(), 1)

    def test_saved_card_survives_timeout_and_anonymous_catalog_never_calls_api(self):
        anime = Anime.objects.create(shikimori_id=1, russian="Сохранённое аниме", synced_at=timezone.now())
        self.api.side_effect = TimeoutError
        with patch("anime_tracker.shikimori.sleep") as sleep:
            response = self.client.get(reverse("anime-detail", args=[anime.pk]))
        self.assertContains(response, anime.russian)
        self.assertContains(response, "Shikimori временно недоступен.")
        self.assertEqual(self.api.call_count, 2)
        sleep.assert_called_once()
        self.api.reset_mock()
        self.client.logout()
        self.assertEqual(self.client.get(reverse("catalog")).status_code, 302)
        self.api.assert_not_called()
