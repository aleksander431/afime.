import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import EpisodeProgress, WatchRoom
from .test_player import FILES, INFO_HASH, MAGNET, UpstreamResponse, json_response


@override_settings(TORRSERVER_URL="http://torrserver.test")
class WatchRoomTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user(username="viewer-one")
        self.client.force_login(self.owner)
        self.friend = Client()
        self.friend.force_login(users.create_user(username="viewer-two"))
        self.room = reverse("watch-room")
        self.state = reverse("watch-room-state")
        self.command = reverse("watch-room-command")
        self.upstream = self.enterContext(patch("anime_tracker.media_services.opener.open"))

    def prepare_source(self, files=FILES):
        self.upstream.side_effect = [
            json_response({"hash": INFO_HASH}), json_response({}),
            json_response({"file_stats": files}), json_response({"file_stats": files}),
        ]
        prepare = self.client.post(reverse("watch-room-prepare"), {"magnet": MAGNET + "&tr=http://example.test/"})
        self.assertRedirects(prepare, self.room, fetch_redirect_response=False)
        self.assertEqual(json.loads(self.upstream.call_args.args[0].data)["link"], f"magnet:?xt=urn:btih:{INFO_HASH}")
        files_url = reverse("watch-room-files")
        self.assertContains(self.client.get(files_url), "data-room-pending")
        listing = self.client.get(files_url)
        self.assertContains(listing, "Открыть для всех")
        self.assertNotContains(listing, "readme.txt")
        self.assertNotContains(self.friend.get(files_url), "Открыть для всех")
        return listing.context["candidate_id"]

    def test_shared_source_has_a_separate_stream_for_each_account(self):
        self.assertContains(self.client.get(self.room), "Смотрим вместе")
        self.assertEqual(self.friend.get(self.state).json()["media_revision"], 0)
        candidate = self.prepare_source()
        select = reverse("watch-room-select")
        fields = {"candidate": candidate, "file": "4"}
        self.assertEqual(self.friend.post(select, fields).status_code, 404)
        self.assertEqual(self.friend.get(self.state).json()["media_revision"], 0)
        self.assertRedirects(self.client.post(select, fields), self.room, fetch_redirect_response=False)

        first = self.client.get(self.room)
        second = self.friend.get(self.room)
        self.assertContains(second, "02.mp4")
        self.assertNotEqual(first.context["token"], second.context["token"])
        self.assertNotIn("torrent", self.friend.session)
        stream = reverse("player-stream", args=[second.context["token"]])
        self.assertEqual(self.client.get(stream).status_code, 404)
        self.assertEqual(Client().get(stream).status_code, 404)
        self.upstream.side_effect = [UpstreamResponse(b"test", 206, {"Content-Range": "bytes 5-8/10"})]
        content = self.friend.get(stream, HTTP_RANGE="bytes=5-8")
        self.assertEqual(content.status_code, 206)
        self.assertEqual(b"".join(content.streaming_content), b"test")
        self.assertFalse(EpisodeProgress.objects.exists())

    def test_play_pause_seek_and_late_join_use_the_same_timeline(self):
        start = timezone.now()
        WatchRoom.objects.create(pk=1, media_revision=1, revision=1, updated_at=start)
        operations = [
            (self.client, 0, "play", 20, 1, 200, False, 20),
            (self.friend, 3, "pause", 23, 1, 409, False, 23),
            (self.friend, 3, "pause", 23, 2, 200, True, 23),
            (self.client, 9, "seek", 100, 3, 200, True, 100),
            (self.friend, 11, "play", 100, 4, 200, False, 100),
        ]
        for client, seconds, action, position, revision, code, paused, expected in operations:
            with self.subTest(action=action, seconds=seconds), patch(
                "anime_tracker.watch_room.timezone.now", return_value=start + timedelta(seconds=seconds),
            ):
                result = client.post(self.command, {"action": action, "position": position, "revision": revision})
                self.assertEqual(result.status_code, code)
                self.assertEqual((result.json()["paused"], result.json()["position"]), (paused, expected))
        with patch("anime_tracker.watch_room.timezone.now", return_value=start + timedelta(seconds=15)):
            joined = self.client.get(self.state)
        self.assertEqual(joined.json(), {"media_revision": 1, "revision": 5, "paused": False, "position": 104})
        self.assertIn("no-store", joined.headers["Cache-Control"])

    def test_room_requires_login_csrf_and_valid_commands(self):
        anonymous = Client()
        self.assertEqual(anonymous.get(self.room).status_code, 302)
        self.assertEqual(anonymous.get(self.state).status_code, 302)
        self.assertEqual(anonymous.post(self.command, {}).status_code, 302)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(self.command, {"action": "play"}).status_code, 403)
        for position in ("NaN", "Infinity", "-1", "9999999"):
            result = self.client.post(self.command, {"action": "play", "position": position, "revision": 1})
            self.assertEqual(result.status_code, 400)
        self.assertEqual(self.client.post(reverse("watch-room-prepare"), {"magnet": "https://example.test/video"}).status_code, 302)
        self.upstream.assert_not_called()
