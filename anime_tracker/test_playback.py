from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from . import episodes, media_services, playback, preferences
from .models import Anime, EpisodeProgress, ProgressState, ReleaseFileMapping
from .test_player import FILES, INFO_HASH, MAGNET


class PlaybackTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="viewer-one")
        self.other = get_user_model().objects.create_user(username="viewer-two")
        self.anime = Anime.objects.create(
            shikimori_id=101, russian="Тестовый тайтл", status="released",
            episodes=3, episodes_aired=3, synced_at=timezone.now(),
        )
        self.client.force_login(self.owner)
        self.torrents = self.enterContext(patch("anime_tracker.player.media_services.torrent_request"))
        self.torrents.return_value = {"hash": INFO_HASH, "file_stats": FILES}
        self.set_torrent(self.client)

    def set_torrent(self, client, files=FILES, number=1, info_hash=INFO_HASH):
        session = client.session
        session["torrent"] = {
            "hash": info_hash,
            "link": MAGNET,
            "title": "Сборник",
            "viewing": {"id": self.anime.pk, "title": self.anime.title, "episode": number},
            "files": media_services.video_files(files),
        }
        session.save()

    def watch(self, index=1, client=None):
        return (client or self.client).get(reverse("player-watch", args=[index]))

    def save(self, token, position=41, duration=300, sequence=1, ended=False, client=None):
        return (client or self.client).post(reverse("player-progress"), {
            "token": token, "position": position, "duration": duration,
            "sequence": sequence, "ended": "1" if ended else "0",
        })

    def next_episode(self, token):
        return self.client.post(reverse("player-next"), {"token": token})

    @patch("anime_tracker.viewing.shikimori.query", return_value=({"animes": [{"id": "101", "malId": "42"}]}, []))
    @patch("anime_tracker.viewing.urlopen")
    def test_opening_and_live_playback_require_current_viewer(self, fetch, query):
        from django.core.cache import cache
        from . import viewing

        for key in ("mal-id:101", "op:101:1:1400"):
            cache.delete(key)
            self.addCleanup(cache.delete, key)
        watch = self.watch()
        self.assertEqual(watch.context["following"], 2)
        data = {"episode": watch.context["progress_token"], "duration": 1400, "position": 123, "id": "a" * 32}
        fetch.return_value.__enter__.return_value.read.return_value = (
            b'{"results":[{"skipType":"op","interval":{"startTime":12,"endTime":102}}]}'
        )
        for _ in range(2):
            self.assertEqual(self.client.post(reverse("player-opening"), data).json(), {"start": 12, "end": 102})
        fetch.assert_called_once_with("https://api.aniskip.com/v2/skip-times/42/1?types=op&episodeLength=1400", timeout=3)
        data.update(buffer=12, height=1080, stalls=2)
        self.assertEqual(self.client.post(reverse("player-heartbeat"), data).status_code, 204)
        self.assertEqual(viewing.active()[0]["buffer"], 12)
        with patch("anime_tracker.viewing.monitoring.record") as event:
            self.client.post(reverse("player-heartbeat"), dict(data, issue="decode"))
            event.assert_called_once_with("decode")
        self.assertEqual(viewing.active()[0]["position"], 123)
        other = Client()
        other.force_login(self.other)
        for name in ("player-opening", "player-heartbeat"):
            self.assertEqual(other.post(reverse(name), data).status_code, 404)
        with patch("anime_tracker.viewing.monotonic", return_value=float("inf")):
            self.assertFalse(viewing.active())

    @patch("anime_tracker.viewing.lookup", side_effect=TimeoutError)
    def test_missing_marker_does_not_block_playback(self, lookup):
        from django.core.cache import cache

        cache.delete("op:101:1:1321")
        self.addCleanup(cache.delete, "op:101:1:1321")
        data = {"episode": self.watch().context["progress_token"], "duration": 1321}
        for _ in range(2):
            self.assertEqual(self.client.post(reverse("player-opening"), data).json(), {})
        lookup.assert_called_once()

    def test_finish_marks_episode_and_opens_next_file_without_a_new_torrent(self):
        watch = self.watch()
        self.assertContains(watch, "Следующая серия")
        token = watch.context["progress_token"]
        self.assertEqual(self.save(token, position=300, ended=True).status_code, 204)
        record = EpisodeProgress.objects.get()
        self.assertTrue(record.watched)
        self.assertEqual(record.position_seconds, 0)
        response = self.next_episode(token)
        self.assertRedirects(response, reverse("player-watch", args=[4]), fetch_redirect_response=False)
        self.assertEqual(self.watch(4).context["viewing"]["episode"], 2)
        self.torrents.assert_not_called()

    def test_next_episode_is_resumable_while_the_stream_is_still_loading(self):
        token = self.watch().context["progress_token"]
        self.assertEqual(self.save(token, position=300, ended=True).status_code, 204)
        self.assertFalse(self.client.get(reverse("home")).context["recent"])

        next_page = self.client.post(reverse("player-next"), {"token": token}, follow=True)
        self.assertEqual(next_page.context["viewing"]["episode"], 2)
        second_device = Client()
        second_device.force_login(self.owner)
        home = second_device.get(reverse("home"))
        self.assertContains(home, "Серия 2 ·")
        self.assertContains(home, "00:00")
        record, = home.context["recent"]
        self.assertEqual((record.number, record.position_seconds, record.last_file_index), (2, 0, 4))

        resume_url = reverse("player-resume", args=[record.pk])
        self.assertRedirects(second_device.post(resume_url), reverse("player-watch", args=[4]))
        self.assertEqual(self.watch(4, client=second_device).context["resume_at"], 0)
        stranger = Client()
        stranger.force_login(self.other)
        self.assertEqual(stranger.post(resume_url).status_code, 404)

    def test_failed_release_switch_can_restore_the_previous_file_and_position(self):
        new_hash = "b" * 40
        source = [{"title": "Другая раздача", "link": f"magnet:?xt=urn:btih:{new_hash}"}]
        with patch("anime_tracker.player.media_services.find_catalog_releases", return_value=(source, False)):
            search = self.client.get(reverse("anime-watch", args=[self.anime.pk]), {"episode": 1})
        release = next(iter(search.context["releases"]))
        watch = self.watch()
        self.assertContains(watch, 'name="current_file" value="1"')
        self.assertEqual(self.save(watch.context["progress_token"]).status_code, 204)

        self.torrents.side_effect = [{"hash": new_hash}, {}, {}]
        picker = reverse("player-files")
        with patch("anime_tracker.player.time", return_value=1000):
            result = self.client.post(reverse("player-select"), {"release": release, "current_file": "1"})
            self.assertRedirects(result, picker, fetch_redirect_response=False)
            self.assertContains(self.client.get(picker), "загружает список файлов")
        with patch("anime_tracker.player.time", return_value=1046):
            failure = self.client.get(picker)
            self.assertContains(failure, "TorrServer не получил список файлов")
            self.assertContains(failure, "Вернуться к предыдущему видео")

        restore = reverse("player-restore-source")
        self.assertEqual(Client().post(restore).status_code, 302)
        self.assertEqual(self.client.get(restore).status_code, 405)
        restored = self.client.post(restore, follow=True)
        self.assertRedirects(restored, reverse("player-watch", args=[1]))
        self.assertEqual(self.client.session["torrent"]["hash"], INFO_HASH)
        self.assertEqual(restored.context["resume_at"], 41)

        self.torrents.side_effect = [{"hash": new_hash}, {"file_stats": FILES}]
        self.client.post(reverse("player-select"), {"release": release, "current_file": "1"})
        self.assertRedirects(self.client.get(picker), reverse("player-watch", args=[1]), fetch_redirect_response=False)
        self.assertContains(
            self.watch(), f'<form id="player-previous-source" action="{restore}" method="post" hidden>',
        )
        self.assertEqual(self.client.session["torrent"]["hash"], new_hash)
        self.assertRedirects(self.client.post(restore), reverse("player-watch", args=[1]))
        self.assertEqual(self.client.session["torrent"]["hash"], INFO_HASH)

    def test_ambiguous_or_missing_file_and_saved_manual_mapping(self):
        duplicate = FILES + [{"id": 8, "path": "Dub/02.mp4"}]
        self.set_torrent(self.client, files=duplicate)
        token = self.watch().context["progress_token"]
        self.assertRedirects(self.next_episode(token), reverse("player-files"), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("player-files")), "Dub/02.mp4")
        self.watch(8)
        self.set_torrent(self.client, files=duplicate)
        self.assertRedirects(
            self.next_episode(token), reverse("player-watch", args=[8]), fetch_redirect_response=False,
        )
        self.set_torrent(self.client, files=FILES[:1])
        self.assertRedirects(
            self.next_episode(token), reverse("anime-watch", args=[self.anime.pk]) + "?episode=2",
            fetch_redirect_response=False,
        )

    def test_episode_strip_switches_to_selected_file_and_checks_ownership(self):
        watch = self.watch()
        self.assertContains(watch, 'aria-label="Серия 1" aria-current="true"')
        token = watch.context["progress_token"]
        endpoint = reverse("player-episode")
        self.assertEqual(self.client.post(endpoint, {"token": token, "episode": 4}).status_code, 404)
        stranger = Client()
        stranger.force_login(self.other)
        self.assertEqual(stranger.post(endpoint, {"token": token, "episode": 2}).status_code, 404)
        self.assertRedirects(
            self.client.post(endpoint, {"token": token, "episode": 2}), reverse("player-watch", args=[4]),
        )
        self.assertEqual(self.watch(4).context["viewing"]["episode"], 2)
        self.torrents.assert_not_called()

    def test_player_offers_a_new_episode_from_a_matching_release_before_catalog_sync(self):
        self.anime.status = Anime.Status.ONGOING
        self.anime.episodes_aired = 1
        self.anime.save(update_fields=["status", "episodes_aired"])
        sources = [
            {"title": "Тестовый тайтл [01–02 из 3]", "link": MAGNET, "season_match": "matched"},
            {"title": "Тестовый тайтл (ТВ-2) [1–3]", "link": "magnet:?xt=urn:btih:" + "b" * 40,
             "season_match": "other"},
        ]
        search_url = reverse("anime-watch", args=[self.anime.pk])
        player_episode = reverse("player-episode")
        with patch("anime_tracker.player.media_services.find_catalog_releases", return_value=(sources, False)):
            search = self.client.get(search_url, {"episode": 1})
        self.assertContains(search, 'aria-label="Серия 2, найдена в раздачах"')
        self.assertNotContains(search, 'aria-label="Серия 3')

        watch = self.watch()
        self.assertContains(watch, 'aria-label="Серия 2, найдена в раздачах"')
        self.assertContains(watch, "Следующая серия")
        token = watch.context["progress_token"]
        self.assertEqual(self.client.post(player_episode, {"token": token, "episode": 3}).status_code, 404)
        self.assertRedirects(
            self.client.post(player_episode, {"token": token, "episode": 2}), reverse("player-watch", args=[4]),
            fetch_redirect_response=False,
        )
        self.set_torrent(self.client, files=FILES[:1])
        watch = self.watch()
        self.assertRedirects(self.next_episode(watch.context["progress_token"]), search_url + "?episode=2",
                             fetch_redirect_response=False)
        self.anime.refresh_from_db()
        self.assertEqual(self.anime.episodes_aired, 1)

    def test_numbered_mkv_opens_automatically_and_manual_correction_is_private(self):
        folder = "Kusuriya no Hitorigoto 3 (WEBRip 1080p)"
        self.torrents.return_value["file_stats"] = [
            {"id": index, "path": f"{folder}/{number:02d}. {folder}.mkv"}
            for number, index in ((2, 4), (3, 0), (1, 8))
        ]
        source = [{"title": "Монолог фармацевта [03x01-03 из 24] (2026) WEBRip 1080p", "link": MAGNET}]
        picker = reverse("player-files")
        endpoint = reverse("player-change-file")

        def select(client):
            with patch("anime_tracker.player.media_services.find_catalog_releases", return_value=(source, False)):
                search = client.get(reverse("anime-watch", args=[self.anime.pk]), {"episode": 1})
            release = next(iter(search.context["releases"]))
            self.assertRedirects(client.post(reverse("player-select"), {"release": release}), picker, fetch_redirect_response=False)
            return client.get(picker)

        self.assertRedirects(select(self.client), reverse("player-watch", args=[8]), fetch_redirect_response=False)
        playing = self.watch(8)
        self.assertContains(playing, "Выбрать другой файл")
        self.assertContains(playing, "Текущий файл")
        token = playing.context["progress_token"]
        self.assertRedirects(self.next_episode(token), reverse("player-watch", args=[4]), fetch_redirect_response=False)

        other = Client()
        other.force_login(self.other)
        self.assertEqual(other.post(endpoint, {"file": "0", "token": token}).status_code, 404)
        self.assertEqual(self.client.post(endpoint, {"file": "99", "token": token}).status_code, 404)
        self.assertRedirects(self.client.post(endpoint, {"file": "0", "token": token}), reverse("player-watch", args=[0]))
        mapping = ReleaseFileMapping.objects.get(state__user=self.owner, number=1)
        self.assertEqual(mapping.file_index, 0)
        self.assertFalse(ReleaseFileMapping.objects.filter(state__user=self.owner, number=2).exists())

        second_device = Client()
        second_device.force_login(self.owner)
        self.assertRedirects(select(second_device), reverse("player-watch", args=[0]), fetch_redirect_response=False)
        self.assertRedirects(select(other), reverse("player-watch", args=[8]), fetch_redirect_response=False)

    def test_file_order_fallback_checks_coverage_and_numbering(self):
        files = media_services.video_files([
            {"id": 8, "path": "Season/Part 10.mkv"},
            {"id": 0, "path": "Season/Part 2.mkv"},
            {"id": 4, "path": "Season/Part 1.mkv"},
            {"id": 9, "path": "Season/Extras/Opening.mkv"},
        ])
        title = "Тестовый тайтл [03x06-08 из 24]"
        self.assertEqual(playback.matching_file(files, 7, title, 24), (0, False))
        self.assertEqual(playback.matching_file(files, 8, title, 24, current_index=0), (8, False))
        self.assertEqual(playback.matching_file(files, 5, title, 24), (None, False))
        self.assertEqual(playback.matching_file(files, 2, "Тестовый тайтл", 3), (0, False))
        self.assertEqual(playback.matching_file(files, 2, "Тестовый тайтл", 24), (None, True))

        for path in ("Season/02.mkv", "Season/01-02.mkv", "Другая озвучка/Part 2.mkv"):
            with self.subTest(path=path):
                changed = {**files, "0": media_services.video_files([{"id": 0, "path": path}])["0"]}
                self.assertEqual(playback.matching_file(changed, 7, title, 24), (None, True))

    def test_release_studios_are_grouped_and_last_studio_follows_the_account(self):
        source = [
            {"title": "[AniLibria / Dream Cast] Тестовый тайтл 1080p", "link": MAGNET},
            {"title": "Тестовый тайтл 720p", "link": f"magnet:?xt=urn:btih:{'b' * 40}"},
        ]
        search_url = reverse("anime-watch", args=[self.anime.pk])
        with patch("anime_tracker.player.media_services.find_catalog_releases", return_value=(source, False)):
            response = self.client.get(search_url, {"episode": 1})
            self.assertContains(response, "Озвучки в раздачах")
            entries = list(response.context["releases"].items())
            self.assertEqual(entries[0][1]["dubs"], ["anilibria", "dreamcast"])
            self.assertEqual(entries[0][1]["quality"], "1080p")
            self.assertEqual(entries[1][1]["dubs"], [])
            selection = self.client.post(reverse("player-select"), {"release": entries[0][0], "dub": "dreamcast"})
            self.assertRedirects(selection, reverse("player-files"), fetch_redirect_response=False)
            self.assertRedirects(self.client.get(reverse("player-files")), reverse("player-watch", args=[1]))
            watch = self.watch()
            self.assertContains(watch, "Озвучки в раздачах")
            self.assertEqual(watch.context["preferred_dub"], "dreamcast")

            second_device = Client()
            second_device.force_login(self.owner)
            self.assertEqual(second_device.get(search_url, {"episode": 2}).context["preferred_dub"], "dreamcast")
            guest = Client()
            guest.force_login(self.other)
            endpoint = reverse("player-dub")
            token = watch.context["progress_token"]
            self.assertEqual(guest.post(endpoint, {"token": token, "dub": "anilibria"}).status_code, 404)
            self.assertEqual(self.client.post(endpoint, {"token": token, "dub": "unknown"}).status_code, 400)
            self.assertEqual(self.client.post(endpoint, {"token": token, "dub": "anilibria"}).status_code, 204)
            self.assertEqual(ProgressState.objects.get(user=self.owner).preferred_dub, "anilibria")
            self.assertEqual(preferences.current(self.owner).last_studio, "anilibria")
            self.assertEqual(preferences.current(self.other).last_studio, "")
            self.assertEqual(guest.get(search_url, {"episode": 2}).context["preferred_dub"], None)

    def test_position_resumes_across_sessions_but_is_private(self):
        token = self.watch().context["progress_token"]
        self.assertEqual(self.save(token, 58).status_code, 204)
        record = EpisodeProgress.objects.get()
        self.assertFalse(record.watched)
        resume = reverse("player-resume", args=[record.pk])
        second_device = Client()
        second_device.force_login(self.owner)
        self.assertContains(second_device.get(reverse("home")), "Продолжить просмотр")
        self.assertEqual(self.save(token, 70, client=second_device).status_code, 404)
        self.assertRedirects(second_device.post(resume), reverse("player-watch", args=[1]))
        self.assertEqual(self.watch(client=second_device).context["resume_at"], 58)
        self.torrents.assert_called_once_with(action="get", hash=INFO_HASH)

        other_client = Client()
        other_client.force_login(self.other)
        self.assertNotContains(other_client.get(reverse("home")), "Продолжить просмотр")
        self.assertEqual(other_client.post(resume).status_code, 404)
        self.set_torrent(other_client)
        other_token = self.watch(client=other_client).context["progress_token"]
        self.assertEqual(self.save(other_token, 104, client=other_client).status_code, 204)
        record.refresh_from_db()
        self.assertEqual(record.position_seconds, 58)
        self.assertEqual(self.watch(client=other_client).context["resume_at"], 104)

    def test_home_shows_latest_resumable_episode_once_per_season(self):
        now = timezone.now()
        self.anime.episodes = self.anime.episodes_aired = 6
        self.anime.save(update_fields=["episodes", "episodes_aired"])
        season = ProgressState.objects.create(user=self.owner, anime=self.anime)
        season_two = Anime.objects.create(pk=102, russian="Тестовый тайтл 2", synced_at=now)
        other_season = ProgressState.objects.create(user=self.owner, anime=season_two)
        stranger = ProgressState.objects.create(user=self.other, anime=self.anime)

        def episode(state, number, minutes):
            mapping = ReleaseFileMapping.objects.create(
                state=state, number=number, info_hash=INFO_HASH, file_index=1,
            )
            return EpisodeProgress.objects.create(
                state=state, number=number, watched=False, position_seconds=40, last_file=mapping,
                last_file_index=1, last_played_at=now - timedelta(minutes=minutes),
            )

        second_season_episode = episode(other_season, 1, 30)
        older_episodes = [episode(season, number, 10 - number) for number in range(1, 6)]
        latest_episode = episode(season, 6, 1)
        other_account_episode = episode(stranger, 2, 0)
        older_seasons = [
            episode(
                ProgressState.objects.create(
                    user=self.owner, anime=Anime.objects.create(pk=1000 + offset, synced_at=now),
                ),
                1, 40 + offset,
            )
            for offset in range(9)
        ]

        home = self.client.get(reverse("home"))
        self.assertEqual(list(home.context["recent"]), [latest_episode, second_season_episode, *older_seasons[:8]])
        self.assertContains(home, 'class="resume-card"', count=10)
        self.assertContains(home, reverse("player-resume", args=[latest_episode.pk]))
        for record in (*older_episodes, other_account_episode, older_seasons[-1]):
            self.assertNotContains(home, reverse("player-resume", args=[record.pk]))
        resumed = self.client.post(reverse("player-resume", args=[latest_episode.pk]), follow=True)
        self.assertEqual(resumed.context["viewing"]["episode"], 6)
        self.assertEqual(resumed.context["resume_at"], 40)

        clear = reverse("resume-clear")
        self.assertEqual(self.client.get(clear).status_code, 405)
        self.assertRedirects(self.client.post(clear), reverse("home"))
        self.assertNotContains(self.client.get(reverse("home")), "Продолжить просмотр")
        self.assertEqual(list(playback.recent_resumable(self.other)), [other_account_episode])
        self.assertEqual(EpisodeProgress.objects.get(pk=latest_episode.pk).position_seconds, 40)

    def test_dismiss_hides_the_season_until_a_new_playback_session_saves_progress(self):
        token = self.watch().context["progress_token"]
        self.assertEqual(self.save(token, position=408, duration=1440).status_code, 204)
        record = EpisodeProgress.objects.get()
        mapping = ReleaseFileMapping.objects.create(
            state=record.state, number=2, info_hash=INFO_HASH, file_index=4,
        )
        EpisodeProgress.objects.create(
            state=record.state, number=2, watched=False, position_seconds=55, last_file=mapping,
            last_file_index=4,
        )
        home = self.client.get(reverse("home"))
        self.assertContains(home, "06:48 из 24:00")
        self.assertContains(home, "Очистить")
        dismiss = reverse("resume-dismiss", args=[record.state_id])
        self.assertContains(home, dismiss)

        other = Client()
        other.force_login(self.other)
        self.assertRedirects(other.post(dismiss), reverse("home"))
        self.assertContains(self.client.get(reverse("home")), "06:48 из 24:00")

        update = self.client.post(dismiss, headers={"X-Afime-Fragment": "resume"})
        self.assertEqual(update.headers["X-Afime-Fragment"], "resume")
        self.assertContains(update, "data-resume-content")
        self.assertNotContains(update, "Продолжить просмотр")
        self.assertEqual(self.save(token, position=409, duration=1440, sequence=2).status_code, 204)
        self.assertNotContains(self.client.get(reverse("home")), "Продолжить просмотр")

        reopened = self.watch()
        self.assertEqual(reopened.context["resume_at"], 409)
        self.assertEqual(self.save(reopened.context["progress_token"], position=410, duration=1440).status_code, 204)
        self.assertContains(self.client.get(reverse("home")), "06:50 из 24:00")

    def test_missing_torrent_is_readded_or_search_is_opened(self):
        token = self.watch().context["progress_token"]
        self.save(token, 67)
        resume = reverse("player-resume", args=[EpisodeProgress.objects.get().pk])
        self.torrents.side_effect = [{}, {"hash": INFO_HASH}, {"file_stats": FILES}]
        self.assertRedirects(self.client.post(resume), reverse("player-files"), fetch_redirect_response=False)
        self.assertEqual(self.torrents.call_args.kwargs["action"], "add")
        self.assertRedirects(self.client.get(reverse("player-files")), reverse("player-watch", args=[1]))
        self.assertEqual(self.watch().context["resume_at"], 67)
        self.torrents.side_effect = [{"file_stats": FILES[1:]}]
        self.assertRedirects(
            self.client.post(resume), reverse("anime-watch", args=[self.anime.pk]) + "?episode=1",
            fetch_redirect_response=False,
        )

    def test_switch_file_offer_and_out_of_order_updates(self):
        original = self.watch().context["progress_token"]
        self.save(original, 58, sequence=2)
        self.save(original, 18)
        self.assertEqual(EpisodeProgress.objects.get().position_seconds, 58)
        changed = self.watch(4)
        self.assertEqual(changed.context["resume_at"], 0)
        self.assertContains(changed, "Продолжить с 0:58")
        self.assertEqual(self.save(original, 75, sequence=3).status_code, 409)
        self.save(changed.context["progress_token"], 82)
        self.assertEqual(self.watch(4).context["resume_at"], 82)
        with transaction.atomic():
            episodes.clear_progress(self.owner, self.anime.pk)
        self.assertEqual(self.save(changed.context["progress_token"], 90, sequence=2).status_code, 404)
        self.assertFalse(EpisodeProgress.objects.exists())

    def test_next_continues_when_automatic_marks_are_off(self):
        self.client.post(reverse("playback-preference"), {})
        for index in (1, 4):
            token = self.watch(index).context["progress_token"]
            self.save(token, position=300, ended=True)
            response = self.next_episode(token)
        self.assertFalse(EpisodeProgress.objects.filter(watched=True).exists())
        self.assertEqual(EpisodeProgress.objects.filter(finished=True).count(), 2)
        self.assertFalse(self.client.get(reverse("home")).context["recent"])
        self.assertRedirects(
            response, reverse("anime-watch", args=[self.anime.pk]) + "?episode=3",
            fetch_redirect_response=False,
        )

    def test_episode_label_avoids_combined_episodes_and_extras(self):
        for filename, label in (
            ("Show S02E03.mkv", (2, 3)), ("Show - 03 [1080p].mp4", (None, 3)),
            ("01. Kusuriya no Hitorigoto 3 (WEBRip 1080p).mkv", (None, 1)),
            ("02 - Show.mkv", (None, 2)), ("01.02.2025.mkv", None),
            ("03.mp4", (None, 3)), ("Show - 03-04.mkv", None),
            ("Show S02E03E04.mkv", None), ("Show S02E03-E04.mkv", None),
            ("Show NCOP 03.mkv", None), ("2025.mp4", None),
        ):
            with self.subTest(filename=filename):
                self.assertEqual(playback.episode_label(filename), label)
