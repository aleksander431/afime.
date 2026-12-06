from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from . import (
    accounts, catalog_views, data_views, episodes, library, mkv_player, notifications, playback, player, schedule, sequel_views,
)
from .views import dismiss_resume, health, home


urlpatterns = [
    path("", home, name="home"),
    path("continue/dismiss/<int:state_id>/", dismiss_resume, name="resume-dismiss"),
    path("continue/clear/", dismiss_resume, name="resume-clear"),
    path("healthz/", health, name="health"),
    path("admin/", admin.site.urls),
    path("accounts/login/", LoginView.as_view(template_name="accounts/login.html"), name="login"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
    path("accounts/link/<slug:token>/", accounts.redeem_link, name="account-link"),
    path("account/", accounts.profile, name="account"),
    path("account/data/", data_views.manage, name="account-data"),
    path("account/data/download/", data_views.download, name="account-data-download"),
    path("account/playback/", playback.preference, name="playback-preference"),
    path("account/timezone/", accounts.set_timezone, name="calendar-timezone"),
    path("account/notifications/", notifications.preference, name="notification-preference"),
    path("catalog/", catalog_views.browse, name="catalog"),
    path("catalog/suggestions/", catalog_views.suggestions, name="catalog-suggestions"),
    path("catalog/<int:anime_id>/", catalog_views.detail, name="anime-detail"),
    path("catalog/<int:anime_id>/personal/", library.change_personal, name="anime-personal"),
    path("catalog/<int:anime_id>/episodes/", episodes.change, name="episode-change"),
    path("catalog/<int:anime_id>/episodes/restart/", episodes.restart, name="episode-restart"),
    path("catalog/<int:anime_id>/watch/", player.catalog_search, name="anime-watch"),
    path("my-list/", library.my_list, name="my-list"),
    path("my-list/<int:anime_id>/remove/", library.remove_entry, name="list-remove"),
    path("calendar/", schedule.calendar, name="calendar"),
    path("sequels/", sequel_views.subscriptions, name="sequels"),
    path("catalog/<int:anime_id>/sequel/", sequel_views.change, name="sequel-subscription"),
    path("notifications/", notifications.inbox, name="notifications"),
    path("notifications/read-all/", notifications.read_all, name="notifications-read-all"),
    path("notifications/<int:notification_id>/read/", notifications.read, name="notification-read"),
    path(
        "notifications/<int:notification_id>/open/", notifications.read, {"open_anime": True},
        name="notification-open",
    ),
    path("player/", player.search, name="player"),
    path("player/magnet/", player.magnet, name="player-magnet"),
    path("player/select/", player.select, name="player-select"),
    path("player/restore-source/", player.restore_source, name="player-restore-source"),
    path("player/release-dubs/", player.release_dubs, name="player-release-dubs"),
    path("player/files/", player.files, name="player-files"),
    path("player/change-file/", player.change_file, name="player-change-file"),
    path("player/watch/<int:index>/", player.watch, name="player-watch"),
    path("player/bind/<int:index>/", player.bind, name="player-bind"),
    path("player/progress/", playback.save, name="player-progress"),
    path("player/dub/", playback.set_dub, name="player-dub"),
    path("player/next/", player.next_episode, name="player-next"),
    path("player/episode/", player.choose_episode, name="player-episode"),
    path("player/resume/<int:record_id>/", player.resume, name="player-resume"),
    path("player/stream/<str:token>/", player.stream, name="player-stream"),
    path("player/assets/<str:filename>", mkv_player.script, name="player-script"),
    path("player/mkv/<str:token>/tracks", mkv_player.tracks, name="player-mkv-tracks"),
    path("player/mkv/<str:token>/<str:audio>/retry/<int:attempt>/<path:asset>", mkv_player.hls, name="player-mkv-hls"),
    path("player/mkv/<str:token>/<str:audio>/<path:asset>", mkv_player.hls, name="player-mkv-hls"),
]
