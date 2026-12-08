from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import TestCase
from django.urls import reverse

from .models import Anime


class StarterTests(TestCase):
    def test_home(self):
        response = self.client.get("/")
        self.assertContains(response, "Каталог аниме")

    def test_home_banner_rotates_among_popular_ongoing_titles(self):
        self.client.force_login(get_user_model().objects.create_user(username="viewer"))
        today = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        titles = [
            Anime.objects.create(
                shikimori_id=count, name=f"Series {count}", popularity=count, status=Anime.Status.ONGOING, synced_at=today,
            )
            for count in range(1, 11)
        ]
        Anime.objects.create(shikimori_id=20, popularity=100, status=Anime.Status.RELEASED, synced_at=today)
        with patch("anime_tracker.views.timezone.now", return_value=today):
            home = self.client.get(reverse("home"))
        featured = home.context["featured"]
        self.assertCountEqual(featured, titles[-5:])
        self.assertCountEqual(home.context["airing"], set(titles[1:]) - {featured[0]})
        self.assertContains(home, "data-feature-slide", count=5)
        self.assertContains(home, "data-feature-slide inert", count=4)
        self.assertContains(home, 'aria-label="Следующий тайтл"')
        self.assertContains(home, f'<h1 id="home-title" tabindex="-1">{featured[0].title}</h1>', html=True)
        with patch("anime_tracker.views.timezone.now", return_value=today + timedelta(days=1)):
            tomorrow = self.client.get(reverse("home"))
        self.assertEqual(tomorrow.context["featured"][0], featured[1])

    def test_health_checks_database(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_health_reports_database_failure(self):
        with patch(
            "anime_tracker.views.connection.cursor",
            side_effect=OperationalError,
        ):
            response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
