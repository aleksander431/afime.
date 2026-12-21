import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from asgiref.testing import ApplicationCommunicator
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import asgi, media_services
from .models import EpisodeProgress, RoomInvitation, WatchRoom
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
        self.presence = reverse("watch-room-presence")
        self.upstream = self.enterContext(patch("anime_tracker.media_services.opener.open"))

    def test_live_snapshot_rejects_foreign_origin_and_missing_access(self):
        headers = [(b"host", b"testserver"), (b"origin", b"https://testserver")]
        scope = {"scheme": "wss", "path": "/together/live/", "headers": headers}
        self.assertIsNone(asgi.snapshot(scope, None))
        headers.append((b"cookie", self.client.cookies.output(header="", sep=";").strip().encode()))
        self.assertEqual(asgi.snapshot(scope, None)["revision"], self.client.get(self.state).json()["revision"])
        self.assertIsNone(asgi.snapshot(scope, "1"))
        headers[1] = (b"origin", b"https://other.test")
        self.assertIsNone(asgi.snapshot(scope, None))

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

    def test_guest_access_is_limited_to_live_room_and_revocable_by_issuer(self):
        endpoint = reverse("room-invitations")
        guest = Client()
        self.assertEqual(guest.post(endpoint, {"minutes": 60}).status_code, 302)
        for minutes in (0, -1, 10081, "invalid"):
            self.assertEqual(self.client.post(endpoint, {"minutes": minutes}).status_code, 400)
        self.client.post(endpoint, {"minutes": 60})
        invite = RoomInvitation.objects.get()
        from .room_access import invite_key
        link = reverse("room-join", args=[invite_key(invite)])
        self.assertContains(self.client.get(self.room), link)
        self.assertNotContains(self.friend.get(self.room), link)
        self.assertEqual(self.friend.post(endpoint, {"revoke": invite.pk}).status_code, 404)
        self.assertEqual(guest.get(link.rstrip("/") + "x/").status_code, 410)
        view = guest.get(link).url
        self.assertEqual(Client().get(view).status_code, 410)
        self.assertNotContains(guest.get(view), "room-magnet")
        self.assertEqual(guest.post(self.command, {}).status_code, 302)
        self.assertEqual(guest.get(reverse("watch-room-files")).status_code, 302)
        room = invite.room
        room.media_revision = 1
        room.info_hash = INFO_HASH
        room.file_index = 1
        room.file_name = "01.mp4"
        room.content_type = "video/mp4"
        room.save()
        self.assertEqual(guest.get(view + "?state=1").json()["media_revision"], 1)
        guest_page = guest.get(view)
        self.assertContains(guest_page, "data-pip")
        self.assertNotContains(guest_page, "data-cinema")
        self.assertContains(self.client.get(self.room), "data-pip")
        token = guest_page.context["token"]
        stream = reverse("player-stream", args=[token])
        self.assertEqual(self.client.get(stream).status_code, 404)
        self.upstream.side_effect = [UpstreamResponse(b"test")]
        self.assertEqual(b"".join(guest.get(stream).streaming_content), b"test")
        room.media_revision = 2
        room.content_type = "video/x-matroska"
        room.save()
        self.assertEqual(guest.get(stream).status_code, 404)
        current = guest.get(view)
        tracks = reverse("player-mkv-tracks", args=[current.context["mkv"]])
        direct = reverse("player-stream", args=[current.context["token"]])
        self.assertEqual(self.client.post(endpoint, {"revoke": invite.pk}).status_code, 200)
        for path in (link, view, view + "?state=1"):
            self.assertEqual(guest.get(path).status_code, 410)
        quality = reverse("quality", args=["mkv", current.context["mkv"], "0", "auto/720-0.ts"])
        for path in (direct, tracks, quality):
            self.assertEqual(guest.get(path).status_code, 404)

    def test_guest_expiry_stops_existing_sessions(self):
        from .room_access import invite_key
        self.client.post(reverse("room-invitations"), {"minutes": 5})
        invite = RoomInvitation.objects.get()
        link = reverse("room-join", args=[invite_key(invite)])
        guest = Client()
        view = guest.get(link).url
        self.assertEqual(guest.get(view).status_code, 200)
        with patch("django.utils.timezone.now", return_value=invite.expires_at):
            self.assertEqual(guest.get(link).status_code, 410)
            self.assertEqual(guest.get(view + "?state=1").status_code, 410)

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

    def test_saved_release_opens_the_next_episode_for_everyone(self):
        files = FILES + [
            {"id": 2, "path": "Season/NCOP.mp4"},
            {"id": 7, "path": "Season/03.mkv"},
            {"id": 8, "path": "Season/03.AniLibria.mka"},
            {"id": 11, "path": "Season 2/S02E03.mkv"},
        ]
        candidate = self.prepare_source(files)
        select = reverse("watch-room-select")
        self.assertRedirects(self.client.post(select, {"candidate": candidate, "file": "4"}), self.room)
        room = WatchRoom.objects.get()
        page = self.friend.get(self.room)
        self.assertContains(page, f'value="magnet:?xt=urn:btih:{INFO_HASH}"')
        self.assertContains(page, "data-room-pending")

        listing_url = reverse("watch-room-files")
        self.upstream.side_effect = [json_response({"file_stats": files}) for _ in range(3)]
        listing = self.friend.get(listing_url)
        self.assertContains(listing, 'name="file" value="4" aria-current="true" disabled')
        self.assertContains(listing, "Следующая серия")
        self.assertContains(listing, "Серия 2")
        switch = {"media_revision": str(room.media_revision), "next": "1"}
        self.assertRedirects(self.friend.post(select, switch), self.room)
        room.refresh_from_db()
        self.assertEqual((room.info_hash, room.file_index, room.file_name), (INFO_HASH, 7, "03.mkv"))
        self.assertEqual((room.position, room.paused), (0, False))
        self.assertEqual([track["id"] for track in room.external_audio], ["mka-8"])
        self.assertEqual(self.client.get(self.state).json()["media_revision"], room.media_revision)
        self.assertContains(self.client.get(self.room), "03.mkv")
        self.assertNotContains(self.client.get(listing_url), "Следующая серия")

        self.assertRedirects(self.client.post(select, switch), self.room)
        self.assertEqual(WatchRoom.objects.get().media_revision, room.media_revision)

    def test_saved_release_can_be_loaded_again_without_losing_the_file_or_position(self):
        room = WatchRoom.objects.create(
            pk=1, info_hash=INFO_HASH, file_index=1, file_name="01.mp4", content_type="video/mp4",
            media_revision=4, revision=5, position=42,
        )
        magnet = f"magnet:?xt=urn:btih:{INFO_HASH}"
        listing_url = reverse("watch-room-files")
        self.upstream.side_effect = [
            json_response({}), json_response({"hash": INFO_HASH}),
            json_response({"file_stats": FILES}), json_response({"file_stats": FILES}),
        ]
        missing = self.client.get(listing_url)
        self.assertContains(missing, f'name="magnet" value="{magnet}"')
        self.assertContains(missing, "Загрузить раздачу заново")
        self.assertRedirects(self.client.post(reverse("watch-room-prepare"), {"magnet": magnet}), self.room)
        self.assertEqual(json.loads(self.upstream.call_args.args[0].data)["link"], magnet)
        self.assertContains(self.client.get(listing_url), 'name="file" value="1" aria-current="true" disabled')
        room.refresh_from_db()
        self.assertEqual((room.file_index, room.position, room.revision), (1, 42, 5))

        new_hash = "b" * 40
        WatchRoom.objects.filter(pk=room.pk).update(
            info_hash=new_hash, file_index=4, file_name="02.mp4", media_revision=6, revision=6,
        )
        self.assertContains(self.client.get(listing_url), 'name="file" value="4" aria-current="true" disabled')
        self.assertEqual(json.loads(self.upstream.call_args.args[0].data)["hash"], new_hash)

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
        self.assertEqual(joined.json(), {
            "media_revision": 1, "revision": 5, "paused": False, "position": 104,
            "auto_next": False, "next_cancelled": False,
        })
        self.assertIn("no-store", joined.headers["Cache-Control"])

    def test_room_autonext_can_be_cancelled_for_everyone_without_resetting_position(self):
        room = WatchRoom.objects.create(
            pk=1, info_hash=INFO_HASH, file_index=1, file_name="01.mp4", content_type="video/mp4",
            media_revision=4, revision=5, position=42, paused=False,
        )
        settings = {"position": 0, "revision": 5, "action": "auto-on"}
        self.assertTrue(self.client.post(self.command, settings).json()["auto_next"])
        self.assertTrue(self.friend.get(self.state).json()["auto_next"])
        settings.update(revision=6, action="cancel-next")
        self.assertTrue(self.friend.post(self.command, settings).json()["next_cancelled"])
        room.refresh_from_db()
        self.assertEqual(room.position, 42)

        select = reverse("watch-room-select")
        self.upstream.side_effect = [json_response({"file_stats": FILES}), json_response({"file_stats": FILES})]
        fields = {"media_revision": 4, "next": "1"}
        self.assertRedirects(self.client.post(select, {**fields, "automatic_revision": 7}), self.room)
        self.assertEqual(WatchRoom.objects.get().file_index, 1)
        self.assertRedirects(self.client.post(select, fields), self.room)
        state = self.friend.get(self.state).json()
        self.assertTrue(state["auto_next"])
        self.assertFalse(state["next_cancelled"])
        self.assertEqual(WatchRoom.objects.get().file_index, 4)

    def test_share_opens_the_selected_file_and_position_with_external_audio(self):
        stats = FILES + [{"id": 7, "path": "Season/03.mkv"}, {"id": 8, "path": "Season/03.AniLibria.mka"}]
        session = self.client.session
        session["torrent"] = {"hash": INFO_HASH, "files": media_services.video_files(stats),
                              "audio_files": media_services.mka_files(stats)}
        session.save()
        page = self.client.get(reverse("player-watch", args=[7]))
        self.assertContains(page, "data-share-video")
        share = reverse("watch-room-share")
        data = {"token": page.context["token"], "mkv": page.context["mkv"], "position": "72.5"}
        self.assertEqual(self.friend.post(share, data).status_code, 404)
        self.assertRedirects(self.client.post(share, data), self.room)
        room = WatchRoom.objects.get()
        self.assertEqual((room.info_hash, room.file_index, room.position, room.paused), (INFO_HASH, 7, 72.5, True))
        self.assertEqual([track["id"] for track in room.external_audio], ["mka-8"])
        self.assertContains(self.friend.get(self.room), "Догнать комнату")
        self.assertRedirects(self.client.post(share, {**data, "position": "0"}), self.room)
        room.refresh_from_db()
        self.assertEqual((room.media_revision, room.position), (1, 72.5))
        self.upstream.assert_not_called()

    def test_sharing_a_different_file_requires_confirmation_of_current_room_video(self):
        session = self.client.session
        session["torrent"] = {"hash": INFO_HASH, "files": media_services.video_files(FILES)}
        session.save()
        page = self.client.get(reverse("player-watch", args=[4]))
        room = WatchRoom.objects.create(pk=1, info_hash=INFO_HASH, file_index=1, file_name="01.mp4",
                                        content_type="video/mp4", media_revision=2, revision=2)
        share = reverse("watch-room-share")
        data = {"token": page.context["token"], "position": "30"}
        confirm = self.client.post(share, data)
        self.assertContains(confirm, 'name="replace_revision" value="2"')
        WatchRoom.objects.filter(pk=room.pk).update(media_revision=3, revision=3)
        stale = self.client.post(share, {**data, "replace_revision": "2"})
        self.assertContains(stale, "Видео в комнате уже сменилось.")
        self.assertEqual(WatchRoom.objects.get().file_index, 1)
        self.assertRedirects(self.client.post(share, {**data, "replace_revision": "3"}), self.room)
        room.refresh_from_db()
        self.assertEqual((room.file_index, room.media_revision, room.position), (4, 4, 30))

    def test_participants_are_listed_once_and_expire_without_a_heartbeat(self):
        first, second, friend = (uuid4().hex for _ in range(3))
        start = timezone.now()
        with patch("anime_tracker.watch_room.timezone.now", return_value=start):
            self.assertEqual(self.send_presence(self.client, first), ["viewer-one"])
            self.assertEqual(self.send_presence(self.client, second), ["viewer-one"])
            self.assertEqual(self.send_presence(self.friend, friend), ["viewer-one", "viewer-two"])

        with patch("anime_tracker.watch_room.timezone.now", return_value=start + timedelta(seconds=44)):
            self.assertEqual(self.send_presence(self.client, first, "heartbeat"), ["viewer-one", "viewer-two"])
        with patch("anime_tracker.watch_room.timezone.now", return_value=start + timedelta(seconds=45)):
            self.assertEqual(self.send_presence(self.client, first, "heartbeat"), ["viewer-one"])
            self.assertEqual(self.send_presence(self.friend, friend, "heartbeat"), ["viewer-one", "viewer-two"])
        self.assertFalse(WatchRoom.objects.exists())

    def send_presence(self, client, visit, action="enter"):
        return client.post(self.presence, {"action": action, "visit": visit}).json()["participants"]

    def test_leaving_is_immediate_and_only_closes_the_callers_visit(self):
        first, second, friend = (uuid4().hex for _ in range(3))
        self.send_presence(self.client, first)
        self.send_presence(self.client, second)
        self.send_presence(self.friend, friend)
        self.assertEqual(self.friend.post(self.presence, {"action": "leave", "visit": first}).status_code, 204)
        self.assertEqual(self.send_presence(self.friend, friend, "heartbeat"), ["viewer-one", "viewer-two"])

        self.assertEqual(self.client.post(self.presence, {"action": "leave", "visit": first}).status_code, 204)
        self.assertEqual(self.send_presence(self.friend, friend, "heartbeat"), ["viewer-one", "viewer-two"])
        self.assertEqual(self.client.post(self.presence, {"action": "leave", "visit": second}).status_code, 204)
        self.assertEqual(self.send_presence(self.friend, friend, "heartbeat"), ["viewer-two"])
        self.assertEqual(self.send_presence(self.client, second, "heartbeat"), ["viewer-two"])
        self.assertEqual(self.send_presence(self.client, uuid4().hex), ["viewer-one", "viewer-two"])

    def test_leave_can_arrive_before_enter(self):
        visit = uuid4().hex
        self.assertEqual(self.client.post(self.presence, {"action": "leave", "visit": visit}).status_code, 204)
        self.assertEqual(self.send_presence(self.client, visit), [])
        self.assertEqual(self.send_presence(self.client, visit, "heartbeat"), [])

    def test_participant_activity_uses_the_most_active_open_tab(self):
        watching, buffering = (uuid4().hex for _ in range(2))
        self.client.post(self.presence, {"action": "enter", "visit": watching, "status": "watching"})
        self.client.post(self.presence, {"action": "enter", "visit": buffering, "status": "loading"})
        guest = {"action": "heartbeat", "visit": uuid4().hex, "status": "reconnecting"}
        self.assertEqual(self.friend.post(self.presence, guest).json()["activity"], {
            "viewer-one": "Смотрит", "viewer-two": "Переподключается",
        })
        self.client.post(self.presence, {"action": "leave", "visit": watching})
        self.assertEqual(self.friend.post(self.presence, guest).json()["activity"]["viewer-one"], "Загрузка")
        self.assertEqual(self.friend.post(self.presence, {**guest, "status": "invalid"}).status_code, 400)

    def test_presence_requires_login_and_a_csrf_protected_post(self):
        self.assertEqual(Client().post(self.presence).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.get(self.presence).status_code, 405)
        self.assertEqual(client.post(self.presence).status_code, 403)
        page = client.get(self.room)
        self.assertContains(page, "В комнате")
        self.assertContains(page, f'data-url="{self.presence}"')
        visit = uuid4().hex
        fields = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value, "visit": visit}
        response = client.post(self.presence, {**fields, "action": "enter"})
        self.assertEqual(response.json(), {"participants": ["viewer-one"], "activity": {"viewer-one": "В комнате"}})
        self.assertIn("no-store", response.headers["Cache-Control"])
        leave = client.post(
            self.presence, urlencode({**fields, "action": "leave"}), content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(leave.status_code, 204)
        self.assertEqual(client.post(self.presence, {**fields, "action": "unknown"}).status_code, 400)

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


class RoomSocketTests(TransactionTestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username="socket-viewer"))
        self.cookie = self.client.cookies.output(header="", sep=";").strip().encode()

    async def test_commit_pushes_state_and_disconnect_removes_listener(self):
        socket = ApplicationCommunicator(asgi.application, {
            "type": "websocket", "scheme": "wss", "path": "/together/live/",
            "headers": [(b"host", b"testserver"), (b"origin", b"https://testserver"), (b"cookie", self.cookie)],
        })
        await socket.send_input({"type": "websocket.connect"})
        self.assertEqual((await socket.receive_output(timeout=3))["type"], "websocket.accept")
        self.assertEqual(json.loads((await socket.receive_output())["text"])["revision"], 0)
        await WatchRoom.objects.acreate(pk=1, revision=1, media_revision=1, position=15)
        state = json.loads((await socket.receive_output(timeout=3))["text"])
        self.assertEqual((state["revision"], state["position"]), (1, 15))
        await socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await socket.wait()
        self.assertFalse(asgi.listeners)

    async def test_other_rooms_and_guest_revocation_do_not_wake_member(self):
        room = await WatchRoom.objects.acreate(pk=1)
        owner = await get_user_model().objects.aget(username="socket-viewer")
        invite = await RoomInvitation.objects.acreate(
            owner=owner, room=room, expires_at=timezone.now() + timedelta(minutes=5),
        )
        session = await self.client.asession()
        await session.aset(f"room-pass-{invite.pk}", True)
        await session.asave()

        async def connect(path):
            channel = ApplicationCommunicator(asgi.application, {
                "type": "websocket", "scheme": "wss", "path": path,
                "headers": [(b"host", b"testserver"), (b"origin", b"https://testserver"), (b"cookie", self.cookie)],
            })
            await channel.send_input({"type": "websocket.connect"})
            self.assertEqual((await channel.receive_output(timeout=3))["type"], "websocket.accept")
            await channel.receive_output()
            return channel

        member = await connect("/together/live/")
        guest = await connect(f"/together/guest/{invite.pk}/live/")
        await WatchRoom.objects.acreate(pk=2)
        await invite.adelete()
        self.assertEqual((await guest.receive_output(timeout=3))["code"], 4403)
        self.assertTrue(await member.receive_nothing(timeout=.15))
        await member.send_input({"type": "websocket.disconnect", "code": 1000})
        await member.wait()
        await guest.wait()
        self.assertFalse(asgi.listeners)
