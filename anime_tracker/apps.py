from django.apps import AppConfig
from django.contrib.admin.apps import AdminConfig
from django.contrib.auth.signals import user_logged_in


class TrackerAdminConfig(AdminConfig):
    default_site = "anime_tracker.integration_admin.TrackerAdminSite"


class AnimeTrackerConfig(AppConfig):
    name = "anime_tracker"
    verbose_name = "Anime Tracker"

    def ready(self):
        from .accounts import remember_session_version

        user_logged_in.connect(remember_session_version)
