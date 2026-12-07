from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Anime, ListEntry, Notification, NotificationPreference, SequelProgress, SequelStage, SequelSubscription
from .test_catalog import api_response


NOW = datetime(2026, 11, 22, 12, tzinfo=UTC)
STEP = timedelta(hours=6, minutes=1)


def related(identifier=102, name="Следующий сезон", status="anons", kind="sequel"):
    return {
        "relationKind": kind, "relationText": "Связь",
        "anime": {"id": str(identifier), "russian": name, "status": status},
    }


@override_settings(SEQUEL_SYNC_INTERVAL_SECONDS=21600)
class SequelTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user(username="sequel-owner")
        self.other = users.objects.create_user(username="sequel-other")
        self.client.force_login(self.owner)
        self.clock = self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        self.api = self.enterContext(patch("anime_tracker.shikimori.opener.open"))
        cache.clear()
        self.addCleanup(cache.clear)
        self.anime = Anime.objects.create(
            pk=101, russian="Первый сезон", status="released", synced_at=NOW, details_synced_at=NOW,
            poster_url="https://example.test/first-season.webp", score="8.24",
        )
        ListEntry.objects.create(user=self.owner, anime=self.anime, status="completed")
        self.change = reverse("sequel-subscription", args=[self.anime.pk])
        self.page = reverse("sequels")

    def response(self, *links, errors=None):
        self.api.return_value = api_response([{"id": str(self.anime.pk), "related": list(links)}], errors=errors)

    def worker(self, step, *links, errors=None):
        self.clock.return_value = NOW + STEP * step
        self.response(*links, errors=errors)
        output = StringIO()
        call_command("sync_releases", "--once", stdout=output)
        return output.getvalue()

    def test_follow_shows_existing_stage_without_notifications_and_ignores_spin_offs(self):
        self.response(
            related(name="Фильм-продолжение", status="released"),
            related(103, "Спин-офф", status="anons", kind="spin_off"),
        )
        self.assertContains(self.client.get(reverse("anime-detail", args=[self.anime.pk])), "Следить за продолжением")
        fragment = self.client.post(self.change, {"follow": "1"}, headers={"X-Afime-Fragment": "personal"})
        self.assertEqual(fragment.headers["X-Afime-Fragment"], "personal")
        self.assertContains(fragment, "Фильм-продолжение")
        self.assertContains(fragment, "Продолжение вышло полностью")
        page = self.client.get(self.page)
        self.assertContains(page, 'class="anime-grid"')
        self.assertContains(page, 'src="https://example.test/first-season.webp"')
        self.assertContains(page, 'class="card-score"')
        self.assertContains(page, "Фильм-продолжение")
        self.assertContains(page, "Продолжение вышло полностью")
        self.assertContains(page, reverse("anime-detail", args=[102]))
        self.assertNotContains(page, "Спин-офф")
        self.assertFalse(Notification.objects.exists())
        self.assertTrue(SequelSubscription.objects.get().baseline_ready)
        self.api.assert_called_once()

    def test_each_new_stage_is_notified_once_through_restarts_and_regressions(self):
        self.response()
        self.assertRedirects(self.client.post(self.change, {"follow": "1"}), reverse(
            "anime-detail", args=[self.anime.pk],
        ) + "#my-anime", fetch_redirect_response=False)
        self.assertContains(self.client.get(self.page), "Жду продолжения")
        self.assertFalse(Notification.objects.exists())
        for index, status in enumerate(("anons", "ongoing", "anons", "ongoing", "released", "released"), 1):
            self.assertIn("Проверено подписанных тайтлов: 1", self.worker(index, related(status=status)))
        self.assertEqual(list(Notification.objects.order_by("stage").values_list("stage", flat=True)), [
            SequelStage.ANNOUNCED, SequelStage.AIRING, SequelStage.RELEASED,
        ])
        self.assertEqual(SequelProgress.objects.get().stage, SequelStage.RELEASED)
        inbox = self.client.get(reverse("notifications"))
        self.assertContains(inbox, "Следующий сезон")
        self.assertContains(inbox, "Продолжение начало выходить")
        self.assertEqual(inbox.context["unread_notice_count"], 3)
        notice = Notification.objects.get(stage=SequelStage.RELEASED)
        self.assertRedirects(
            self.client.post(reverse("notification-open", args=[notice.pk])),
            reverse("anime-detail", args=[102]), fetch_redirect_response=False,
        )
        notice.refresh_from_db()
        self.assertIsNotNone(notice.read_at)

    def test_skipped_stages_report_only_current_and_settings_are_independent(self):
        self.response()
        self.client.post(self.change, {"follow": "1"})
        pref = reverse("notification-preference")
        self.client.post(pref, {})
        self.worker(1, related(status="ongoing"))
        self.assertEqual(Notification.objects.get().stage, SequelStage.AIRING)
        self.client.post(pref, {"topic": "sequels"})
        settings = NotificationPreference.objects.get(user=self.owner)
        self.assertFalse(settings.new_episodes)
        self.assertFalse(settings.sequels)
        self.worker(2, related(status="released"))
        self.client.post(pref, {"new_episodes": "1"})
        settings.refresh_from_db()
        self.assertTrue(settings.new_episodes)
        self.assertFalse(settings.sequels)
        self.client.post(pref, {"topic": "sequels", "sequels": "1"})
        self.worker(3, related(status="released"))
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(SequelProgress.objects.get().stage, SequelStage.RELEASED)

    def test_partial_data_preserves_known_relationship_and_does_not_create_notices(self):
        self.response(related(status="anons"))
        self.client.post(self.change, {"follow": "1"})
        self.worker(1, errors=[["animes", 0, "related", 0, "anime", "status"]])
        self.assertContains(self.client.get(self.page), "Shikimori вернул часть данных.")
        self.assertContains(self.client.get(self.page), "Продолжение анонсировано")
        self.assertFalse(Notification.objects.exists())
        self.worker(2, related(status="ongoing"))
        self.assertEqual(Notification.objects.get().stage, SequelStage.AIRING)

    def test_subscriptions_are_private_and_unsubscribing_stops_future_updates(self):
        self.assertEqual(Client().get(self.page).status_code, 302)
        self.response()
        self.client.post(self.change, {"follow": "1"})
        self.client.post(self.change, {"follow": "1"})
        page = self.client.get(self.page)
        self.assertContains(page, f'<form class="sequel-unsubscribe" method="post" action="{self.change}" data-list-action="unsubscribe">')
        self.assertContains(page, 'name="follow" value="0" aria-label="Отписаться от продолжений «Первый сезон»"')
        self.assertContains(page, '<span aria-hidden="true">×</span>')
        other = Client()
        other.force_login(self.other)
        self.assertNotContains(other.get(self.page), "Первый сезон")
        self.assertEqual(other.get(self.change).status_code, 405)
        self.assertEqual(other.post(self.change, {"follow": "1"}).status_code, 403)
        other.post(self.change, {"follow": "0"})
        self.assertEqual(SequelSubscription.objects.get().user, self.owner)
        self.assertRedirects(self.client.post(self.change, {"follow": "0", "back": "sequels"}), self.page)
        self.assertFalse(SequelSubscription.objects.exists())
        self.assertIn("Проверено подписанных тайтлов: 0", self.worker(1, related()))
        self.api.assert_called_once()

    def test_inline_unsubscribe_can_restore_progress_and_order_once(self):
        subscription = SequelSubscription.objects.create(
            user=self.owner, anime=self.anime, created_at=NOW - STEP, baseline_ready=True,
        )
        SequelProgress.objects.create(subscription=subscription, sequel_id=102, stage=SequelStage.AIRING)
        headers = {"X-Afime-Fragment": "list-action"}
        self.assertEqual(self.client.post(self.change, {"follow": "0"}, headers=headers).status_code, 204)
        self.assertFalse(SequelSubscription.objects.exists())

        other = Client()
        other.force_login(self.other)
        self.assertEqual(other.post(self.change, {"follow": "undo"}, headers=headers).status_code, 400)
        self.assertEqual(self.client.post(self.change, {"follow": "undo"}, headers=headers).status_code, 204)
        restored = SequelSubscription.objects.get(user=self.owner)
        self.assertEqual(restored.created_at, NOW - STEP)
        self.assertTrue(restored.baseline_ready)
        self.assertEqual(restored.stages.get().stage, SequelStage.AIRING)
        self.assertEqual(self.client.post(self.change, {"follow": "undo"}, headers=headers).status_code, 400)
        self.api.assert_not_called()

    def test_scroll_load_returns_only_the_next_batch_of_own_subscriptions(self):
        titles = [
            Anime(pk=200 + index, russian=f"Подписка {index}", synced_at=NOW)
            for index in range(26)
        ]
        Anime.objects.bulk_create(titles)
        SequelSubscription.objects.bulk_create([
            SequelSubscription(user=self.owner, anime=anime) for anime in titles[:-1]
        ] + [SequelSubscription(user=self.other, anime=titles[-1])])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        first = client.get(self.page)
        self.assertContains(first, 'class="sequel-card"', count=24)
        self.assertContains(first, 'data-catalog-more="sequels"')
        self.assertNotContains(first, "Страницы подписок")
        self.assertNotContains(first, 'data-anime-id="200"')
        next_url = self.page + first.context["next_page"]

        last = client.get(next_url, headers={"X-Afime-Fragment": "sequels"})
        self.assertEqual(last.headers["X-Afime-Fragment"], "sequels")
        self.assertContains(last, 'class="sequel-card"', count=1)
        self.assertContains(last, 'data-anime-id="200"')
        self.assertNotContains(last, 'data-anime-id="225"')
        self.assertNotContains(last, "data-catalog-next")
        self.assertNotContains(last, "<h1>")
        self.assertContains(client.get(next_url), "<h1>Продолжения</h1>")

        self.assertEqual(client.post(
            reverse("sequel-subscription", args=[224]), {"follow": "0", "back": "sequels"},
            headers={"X-CSRFToken": client.cookies["csrftoken"].value, "X-Afime-Fragment": "list-action"},
        ).status_code, 204)
        batch = client.get(next_url, headers={"X-Afime-Fragment": "sequels", "X-Afime-List-Offset": "23"})
        self.assertContains(batch, 'class="sequel-card"', count=1)
        self.assertContains(batch, 'data-anime-id="200"')

        self.assertRedirects(
            client.post(
                reverse("sequel-subscription", args=[200]), {"follow": "0", "back": "sequels"},
                headers={"X-CSRFToken": client.cookies["csrftoken"].value},
            ),
            self.page,
        )
        self.assertFalse(SequelSubscription.objects.filter(user=self.owner, anime_id=200).exists())
