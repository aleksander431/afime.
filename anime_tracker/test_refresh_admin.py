from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class ScheduleTests(TestCase):
    def test_schedule_permissions_and_controls(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(REFRESH_CONTROL=root, REFRESH_REPORTS=root))
        (root / "schedule").write_text("knaben\nbaibako\n")
        (root / "rutracker.json").write_text('{"phase":"failed","success":123,"failures":2}')
        url = reverse("admin:tracker-schedule")
        action = {"tracker": "rutracker", "action": "pause"}
        self.client.force_login(get_user_model().objects.create_user(username="staff", is_staff=True))
        self.assertEqual(self.client.post(url, action).status_code, 403)
        self.client.force_login(get_user_model().objects.create_superuser(username="admin"))
        self.assertEqual(self.client.post(url, dict(action, tracker="../file")).status_code, 403)
        self.assertContains(self.client.get(reverse("admin:integrations")), "Больше суток")
        self.assertEqual(self.client.post(url, action).status_code, 302)
        self.assertTrue((root / "rutracker.paused").exists())
        self.client.post(url, dict(action, action="resume"))
        self.assertFalse((root / "rutracker.paused").exists())
        with self.settings(LITE=True, LITE_SEARCH=False):
            self.assertEqual(self.client.post(url, action).status_code, 403)
        with self.settings(LITE=True, LITE_SEARCH=True):
            self.assertEqual(self.client.post(url, dict(action, tracker="knaben")).status_code, 302)
            self.assertTrue((root / "knaben.paused").exists())
