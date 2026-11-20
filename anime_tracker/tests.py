from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase


class StarterTests(TestCase):
    def test_home(self):
        response = self.client.get("/")
        self.assertContains(response, "Стартовое приложение запущено.")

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
