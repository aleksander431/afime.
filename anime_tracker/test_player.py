import json
from base64 import b32encode
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
from xml.sax.saxutils import escape

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import dubs, rutracker_details
from .models import Anime, CastStream


INFO_HASH = "a" * 40
MAGNET = f"magnet:?xt=urn:btih:{INFO_HASH}&dn=test"
ITEM = f"""
  <item>
    <title>Тестовый сборник</title>
    <jackettindexer id="fixture">Fixture</jackettindexer>
    <enclosure url="{escape(MAGNET)}" type="application/x-bittorrent" />
    <torznab:attr name="seeders" value="3" />
  </item>
"""
FILES = [
    {"id": 1, "path": "Season/01.mp4"},
    {"id": 4, "path": "Season/02.mp4"},
    {"id": 5, "path": "Season/readme.txt"},
]


class UpstreamResponse(BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}

    def getcode(self):
        return self.status


def json_response(body):
    return UpstreamResponse(json.dumps(body).encode())


def torznab_response(items=""):
    return UpstreamResponse(
        f'<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">'
        f"<channel>{items}</channel></rss>".encode()
    )


@override_settings(
    JACRED_URL="http://jacred.test", JACRED_API_KEY="fixture-key",
    TORRSERVER_URL="http://torrserver.test", KNABEN_SEARCH_URL="",
)
class PlayerTests(TestCase):
    def setUp(self):
        self.viewer = get_user_model().objects.create_user(username="source-viewer")
        self.client.force_login(self.viewer)
        opener = patch("anime_tracker.media_services.opener.open")
        self.upstream = opener.start()
        self.addCleanup(opener.stop)

    def prepare_player(self, files):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.viewer)
        self.upstream.side_effect = [
            torznab_response(ITEM),
            json_response({"hash": INFO_HASH}),
            json_response({"hash": INFO_HASH}), json_response({"file_stats": files}),
        ]
        search = client.get("/player/", {"q": "Тест & видео"})
        self.assertContains(search, "Тестовый сборник")
        self.assertContains(search, "Fixture")
        self.assertContains(search, "Раздающих: 3")
        self.assertNotContains(search, "fixture-key")
        release = next(iter(search.context["releases"]))
        self.assertNotIn("fixture-key", search.context["releases"][release]["link"])
        search_request = self.upstream.call_args.args[0]
        url = urlsplit(search_request.full_url)
        self.assertEqual(url.path, "/torznab/api")
        self.assertEqual(parse_qs(url.query), {"t": ["search"], "q": ["Тест & видео"], "limit": ["50"]})
        self.assertEqual(search_request.get_header("X-api-key"), "fixture-key")
        self.assertEqual(client.post("/player/select/", {"release": release}).status_code, 403)
        selection = client.post(
            "/player/select/", {"release": release}, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
        )
        self.assertRedirects(selection, "/player/files/", fetch_redirect_response=False)
        self.assertEqual(json.loads(self.upstream.call_args.args[0].data), {
            "action": "add", "link": MAGNET, "title": "Тестовый сборник",
        })
        self.assertContains(client.get("/player/files/"), "загружает список файлов")
        result = client.get("/player/files/")
        self.assertNotContains(result, "readme.txt")
        return client, result

    def test_cast_grant_is_bound_to_one_file_and_can_be_revoked_only_by_owner(self):
        client, _ = self.prepare_player(FILES)
        watch = client.get("/player/watch/4/")
        self.assertContains(watch, "data-cast-source")
        data = {"token": watch.context["token"]}
        start = reverse("cast-start")
        self.assertEqual(client.post(start, data).status_code, 403)
        self.assertEqual(self.client.post(start, data).status_code, 404)
        csrf = client.cookies["csrftoken"].value
        link = client.post(start, data, HTTP_X_CSRFTOKEN=csrf).json()
        receiver = Client()
        path = link["path"]
        self.assertNotIn(data["token"], path)
        resume = reverse("cast-resume")
        payload = {**data, "path": path}
        self.assertEqual(client.post(resume, payload, HTTP_X_CSRFTOKEN=csrf).json()["stop"], link["stop"])
        self.assertEqual(client.post(resume, {**payload, "room": 1}, HTTP_X_CSRFTOKEN=csrf).status_code, 404)
        other_file = client.get("/player/watch/1/").context["token"]
        wrong_file = {**payload, "token": other_file}
        self.assertEqual(client.post(resume, wrong_file, HTTP_X_CSRFTOKEN=csrf).status_code, 404)
        self.assertEqual(self.client.post(resume, payload).status_code, 404)
        self.assertEqual(receiver.options(path)["Access-Control-Allow-Origin"], "*")
        self.assertEqual(receiver.get(path + "/other").status_code, 404)
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.client.post(link["stop"])
        self.upstream.side_effect = [UpstreamResponse(b"5678", 206, {"Content-Range": "bytes 5-8/10"})]
        response = receiver.get(path, HTTP_RANGE="bytes=5-8")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")
        self.assertEqual(b"".join(response.streaming_content), b"5678")
        self.assertEqual(self.upstream.call_args.args[0].get_header("Range"), "bytes=5-8")
        self.assertEqual(client.post(link["stop"], HTTP_X_CSRFTOKEN=csrf).status_code, 204)
        self.assertEqual(receiver.get(path).status_code, 404)

    @patch("anime_tracker.transcoding.shutil.which", return_value="ffmpeg")
    @patch("anime_tracker.transcoding.probe")
    def test_quality_is_session_bound_and_cast_permission_can_be_revoked(self, probe, _which):
        client, _ = self.prepare_player(FILES)
        watch = client.get("/player/watch/4/")
        token = watch.context["token"]
        path = reverse("quality", args=["file", token, "0", "info"])
        self.assertContains(watch, path)
        self.assertEqual(Client().get(path).status_code, 404)
        probe.assert_not_called()
        probe.return_value = {"width": 2560, "height": 1440, "duration": 7}
        self.assertEqual(list(client.get(path).json()["levels"]), ["360", "480", "720", "1080", "1440"])
        prefix = path.removesuffix("info")
        for asset in ("2160/master.m3u8", "auto/2160.m3u8", "auto/2160-0.ts", "720/720-2.ts",
                      "720/1440-0.ts"):
            self.assertEqual(client.get(prefix + asset).status_code, 404)
        csrf = client.cookies["csrftoken"].value
        link = client.post(reverse("cast-start"), {"token": token, "quality": "1440"},
                           HTTP_X_CSRFTOKEN=csrf).json()
        receiver = Client()
        self.assertContains(receiver.get(link["path"]), "1440.m3u8")
        low = link["path"].replace("/1440/", "/low1440/")
        self.assertContains(receiver.get(low), "RESOLUTION=2560x1440")
        self.assertContains(receiver.get(low.replace("master", "1440")), "1440-0.ts")
        self.assertEqual(receiver.get(low.replace("low1440", "low2160")).status_code, 404)
        self.assertEqual(receiver.get(low.replace("low1440", "low720")).status_code, 404)
        resumed = client.post(reverse("cast-resume"), {"token": token, "path": low},
                              HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(resumed.json()["path"], low)
        self.assertNotIn(token, link["path"])
        self.assertEqual(client.post(link["stop"], HTTP_X_CSRFTOKEN=csrf).status_code, 204)
        self.assertEqual(receiver.get(link["path"]).status_code, 404)

        def grant():
            return client.post(reverse("cast-start"), {"token": token, "quality": "720"},
                               HTTP_X_CSRFTOKEN=csrf).json()

        def report(item):
            return client.post(item["stop"], {"failed": "720"}, HTTP_X_CSRFTOKEN=csrf).json()

        self.assertEqual(report(grant())["stage"], "none")
        item = grant()
        self.assertEqual(receiver.post(item["stop"], {"failed": "720"}).status_code, 302)
        self.assertEqual(receiver.get(item["path"]).status_code, 200)
        self.assertEqual(report(item)["stage"], "master")
        item = grant()
        base = item["path"].removesuffix("master.m3u8")
        self.assertEqual(receiver.get(base + "720.m3u8").status_code, 200)
        self.assertEqual(receiver.get(base + "720-9.ts").status_code, 404)
        result = report(item)
        self.assertEqual((result["stage"], result["status"]), ("segment", 404))
        self.assertNotIn(token, str(result))
        self.assertEqual(receiver.get(item["path"]).status_code, 404)
        from .cast_reports import recent
        diagnostic = recent()[0]
        self.assertEqual(diagnostic["steps"][-1]["status"], 404)
        self.assertNotIn(item["path"].split("/")[3], str(diagnostic))
        self.assertNotIn(token, str(diagnostic))
        item = grant()
        event = {"quality": "720", "result": "ready"}
        self.client.force_login(get_user_model().objects.create_user(username="other-cast-viewer"))
        self.assertEqual(self.client.post(item["event"], event).status_code, 404)
        self.assertEqual(client.post(item["event"], event, HTTP_X_CSRFTOKEN=csrf).status_code, 204)
        self.assertEqual(recent()[0]["steps"][0]["status"], "ready")
        self.assertEqual(client.post(item["event"], dict(event, result="secret"),
                                     HTTP_X_CSRFTOKEN=csrf).status_code, 400)

    def test_cast_hls_uses_selected_audio_and_expires(self):
        client, _ = self.prepare_player([{"id": 9, "path": "episode.mkv"}])
        watch = client.get("/player/watch/9/")
        data = {"token": watch.context["token"], "mkv": watch.context["mkv"], "audio": "2"}
        csrf = client.cookies["csrftoken"].value
        link = client.post(reverse("cast-start"), data, HTTP_X_CSRFTOKEN=csrf).json()
        grant = CastStream.objects.get()
        prefix = link["path"].removesuffix("master.m3u8")
        self.upstream.side_effect = [
            UpstreamResponse(f"#EXTM3U\n/gst/{INFO_HASH}.{grant.pk.hex}-2/video.m3u8\n".encode()),
            UpstreamResponse(b"fragment"),
        ]
        receiver = Client()
        master = receiver.get(link["path"])
        self.assertContains(master, prefix + "video.m3u8")
        self.assertNotContains(master, "/gst/")
        self.assertEqual(parse_qs(urlsplit(self.upstream.call_args.args[0].full_url).query)["audio"], ["2"])
        segment = receiver.get(prefix + "seg/1.m4s")
        self.assertEqual(b"".join(segment.streaming_content), b"fragment")
        CastStream.objects.update(expires_at=timezone.now())
        self.assertEqual(receiver.get(link["path"]).status_code, 404)
        self.assertEqual(receiver.get(prefix + "seg/1.m4s").status_code, 404)

    def test_manual_magnet_validates_input_before_contacting_torrserver(self):
        url = reverse("player-magnet")
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(url).status_code, 302)
        client.force_login(get_user_model().objects.create_user(username="magnet-input"))
        self.assertContains(client.get(url), "Magnet-ссылка")
        self.assertEqual(client.post(url, {"magnet": MAGNET}).status_code, 403)
        for invalid in ("", "https://example.test/file.torrent", "magnet:?xt=urn:btih:invalid", MAGNET + "x" * 8192):
            with self.subTest(magnet=invalid[:64]):
                result = client.post(url, {"magnet": invalid}, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
                self.assertContains(result, "Вставьте magnet-ссылку", status_code=400)
        self.upstream.assert_not_called()

    def test_manual_magnet_opens_a_collection_and_supports_range_requests(self):
        self.client.force_login(get_user_model().objects.create_user(username="magnet-viewer"))
        self.upstream.side_effect = [
            json_response({"hash": INFO_HASH}), json_response({"file_stats": FILES}),
            UpstreamResponse(b"5678", 206, {"Content-Range": "bytes 5-8/10"}),
        ]
        magnet_url = reverse("player-magnet")
        encoded_hash = b32encode(bytes.fromhex(INFO_HASH)).decode()
        submitted = f" magnet:?xt=urn:btih:{encoded_hash}&tr=https://tracker.example.test/announce&dn=test "
        result = self.client.post(magnet_url, {"magnet": submitted})
        self.assertRedirects(result, reverse("player-files"), fetch_redirect_response=False)
        request = self.upstream.call_args.args[0]
        self.assertEqual(request.full_url, "http://torrserver.test/torrents")
        self.assertEqual(json.loads(request.data)["link"], f"magnet:?xt=urn:btih:{INFO_HASH}")

        files = self.client.get(reverse("player-files"))
        self.assertContains(files, f'href="{magnet_url}" aria-current="page">Плеер</a>')
        self.assertContains(files, "01.mp4")
        self.assertContains(files, "02.mp4")
        self.assertNotContains(files, "readme.txt")
        watch = self.client.get(reverse("player-watch", args=[4]))
        self.assertContains(watch, "Выбрать другой файл")
        self.assertContains(watch, reverse("player-magnet-progress"))
        stream = reverse("player-stream", args=[watch.context["token"]])
        self.assertEqual(Client().get(stream).status_code, 404)
        response = self.client.get(stream, HTTP_RANGE="bytes=5-8")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 5-8/10")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        self.assertEqual(b"".join(response.streaming_content), b"5678")

    def test_manual_magnet_with_one_video_skips_file_selection(self):
        self.client.force_login(get_user_model().objects.create_user(username="magnet-video"))
        self.upstream.side_effect = [json_response({"hash": INFO_HASH}), json_response({"file_stats": FILES[:1]})]
        result = self.client.post(reverse("player-magnet"), {"magnet": MAGNET}, follow=True)
        self.assertEqual(result.redirect_chain, [(reverse("player-files"), 302), (reverse("player-watch", args=[1]), 302)])
        self.assertContains(result, "<video controls playsinline")

    def test_manual_magnet_saves_the_last_file_and_position_for_the_account(self):
        owner = get_user_model().objects.create_user(username="magnet-owner")
        self.client.force_login(owner)
        self.upstream.side_effect = [
            json_response({"hash": INFO_HASH}), json_response({"file_stats": FILES}),
            json_response({"hash": INFO_HASH}), json_response({"file_stats": FILES}),
        ]
        magnet_url = reverse("player-magnet")
        progress_url = reverse("player-magnet-progress")
        first = reverse("player-watch", args=[1])
        second = reverse("player-watch", args=[4])
        self.client.post(magnet_url, {"magnet": MAGNET})
        self.client.get(reverse("player-files"))
        watch = self.client.get(first)
        self.assertContains(watch, f'href="{second}" data-player-next>Следующая серия</a>')
        payload = {
            "token": watch.context["magnet_progress_token"], "position": 75, "duration": 1200, "sequence": 1,
        }
        self.assertEqual(self.client.post(progress_url, payload).status_code, 204)
        friend = Client()
        friend.force_login(get_user_model().objects.create_user(username="magnet-friend"))
        self.assertNotContains(friend.get(magnet_url), INFO_HASH)
        self.assertEqual(friend.post(progress_url, payload).status_code, 404)

        returning = Client()
        returning.force_login(owner)
        saved = returning.get(magnet_url)
        canonical = f"magnet:?xt=urn:btih:{INFO_HASH}"
        self.assertContains(saved, f'value="{canonical}"')
        self.assertContains(saved, "01.mp4 · 1:15")
        resumed = returning.post(magnet_url, {"magnet": canonical}, follow=True)
        self.assertEqual(resumed.request["PATH_INFO"], first)
        self.assertEqual(resumed.context["resume_at"], 75)
        self.assertEqual(returning.get(second).context["resume_at"], 0)
        self.assertEqual(self.client.post(progress_url, {**payload, "position": 110, "sequence": 2}).status_code, 204)
        self.assertContains(returning.get(magnet_url), "02.mp4")
        self.assertNotContains(returning.get(magnet_url), "1:50")

    @override_settings(KNABEN_SEARCH_URL="https://knaben.test/v2/search")
    def test_catalog_search_checks_every_distinct_title_and_preserves_viewing_context(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(get_user_model().objects.create_user(username="catalog-player"))
        anime = Anime.objects.create(
            shikimori_id=54492, russian="Монолог фармацевта", name="Kusuriya no Hitorigoto",
            english="The Apothecary Diaries", japanese="薬屋のひとりごと",
            synonyms=["Записки аптекаря", "записки аптекаря"], synced_at=timezone.now(),
        )
        found_queries = set()

        def upstream(request, *, timeout):
            url = urlsplit(request.full_url)
            if url.hostname == "torrserver.test":
                return json_response({"hash": INFO_HASH, "file_stats": FILES})
            if url.path == "/api/v1.0/torrents":
                return json_response([])
            query = parse_qs(url.query)["q"][0]
            found_queries.add((url.hostname, query))
            if url.hostname == "knaben.test":
                return json_response({"hits": [{"title": "Монолог фармацевта 1080p", "magnetUrl": MAGNET}]})
            return torznab_response(ITEM.replace("Тестовый сборник", "Записки аптекаря 1080p")
                                   if query == "Записки аптекаря" else "")

        self.upstream.side_effect = upstream
        url = reverse("anime-watch", args=[anime.pk])
        self.assertEqual(Client().get(url).status_code, 302)
        search = self.client.get(url, {"episode": 6})
        self.assertNotContains(search, "Проверка плеера")
        self.assertContains(search, "Серия 6")
        self.assertEqual(len(search.context["releases"]), 1)
        self.assertEqual(found_queries, {
            (site, title) for site in ("jacred.test", "knaben.test")
            for title in ("Монолог фармацевта", "Kusuriya no Hitorigoto", "The Apothecary Diaries",
                          "薬屋のひとりごと", "Записки аптекаря")
        })
        release = next(iter(search.context["releases"]))
        self.assertRedirects(self.client.post(reverse("player-select"), {"release": release}), reverse("player-files"))
        watch = self.client.get(reverse("player-watch", args=[4]))
        self.assertContains(watch, "Монолог фармацевта")
        self.assertContains(watch, "Серия 6")
        self.assertContains(watch, "02.mp4")

    @override_settings(KNABEN_SEARCH_URL="https://knaben.test/v2/search")
    def test_catalog_season_search_uses_russian_base_and_prefers_russian_trackers(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(get_user_model().objects.create_user(username="season-player"))
        anime = Anime.objects.create(
            pk=58514, russian="Монолог фармацевта 2", name="Kusuriya no Hitorigoto 2nd Season",
            english="The Apothecary Diaries Season 2", japanese="薬屋のひとりごと 第2期",
            synonyms=["Записки аптекаря 2"], synced_at=timezone.now(),
        )

        def item(title, tracker, identifier, seeders):
            return ITEM.replace("Тестовый сборник", title).replace("Fixture", tracker).replace(
                INFO_HASH, identifier * 40,
            ).replace('value="3"', f'value="{seeders}"')

        def upstream(request, *, timeout):
            url = urlsplit(request.full_url)
            if url.path == "/api/v1.0/torrents":
                return json_response([])
            query = parse_qs(url.query)["q"][0]
            if url.hostname == "knaben.test":
                return json_response({"hits": [{
                    "title": "The Apothecary Diaries Season 2 1080p", "tracker": "Nyaa.si",
                    "magnetUrl": MAGNET, "seeders": 300,
                }] if "Apothecary" in query else []})
            results = {
                "Записки аптекаря": (
                    item("Записки аптекаря (ТВ-1) [1080p]", "rutracker", "b", 320)
                    + item("Записки аптекаря (ТВ-2) [24 из 24] [1080p]", "RuTracker.org", "a", 12)
                ),
                "Монолог фармацевта 2": (
                    item("Монолог фармацевта 2 [02x01-24] [1080p]", "rutor", "c", 21)
                    + item("Монолог фармацевта 2 (ТВ-2) [720p]", "aniliberty", "d", 40)
                ),
                "薬屋のひとりごと 第2期": item("Чужой тайтл 2nd Season", "rutracker", "e", 900),
            }
            return torznab_response(results.get(query, ""))

        self.upstream.side_effect = upstream
        response = self.client.get(reverse("anime-watch", args=[anime.pk]), {"episode": 3})
        self.assertContains(response, "Записки аптекаря (ТВ-2)")
        self.assertNotContains(response, "Чужой тайтл")
        self.assertContains(response, "Другой сезон")
        results = list(response.context["releases"].values())
        self.assertEqual([release["indexer"] for release in results], [
            "RuTracker.org", "rutor", "aniliberty", "rutracker",
        ])
        self.assertEqual(results[-1]["season_match"], "other")

    def test_refresh_uses_new_releases_from_jacred_index_even_when_torznab_omits_them(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(get_user_model().objects.create_user(username="index-player"))
        anime = Anime.objects.create(
            shikimori_id=61000, russian="Монолог фармацевта 3", name="Kusuriya no Hitorigoto 3rd Season",
            synonyms=["Записки аптекаря 3"], synced_at=timezone.now(),
        )
        indexed = []

        def upstream(request, *, timeout):
            url = urlsplit(request.full_url)
            if url.path == "/api/v1.0/torrents":
                self.assertEqual(parse_qs(url.query), {
                    "search": ["Монолог фармацевта"], "altname": ["Записки аптекаря"],
                })
                self.assertEqual(request.get_header("X-api-key"), "fixture-key")
                return json_response(indexed)
            self.assertEqual(url.path, "/torznab/api")
            return torznab_response(ITEM.replace(
                "Тестовый сборник", "Монолог фармацевта [03x01-07 из 24] [1080p]",
            ).replace("Fixture", "rutor"))

        self.upstream.side_effect = upstream
        url = reverse("anime-watch", args=[anime.pk])
        old = self.client.get(url, {"episode": 7})
        self.assertContains(old, "rutor")
        self.assertNotContains(old, "rutracker")
        indexed.append({
            "title": "Записки аптекаря (ТВ-3, часть 1) / Монолог фармацевта 3 [1-10 из 12] [1080p]",
            "tracker": "rutracker", "magnet": MAGNET, "sid": 12,
            "url": "https://rutracker.org/forum/viewtopic.php?t=6723300",
        })
        cached = self.client.get(url, {"episode": 7})
        self.assertNotContains(cached, "rutracker")

        refreshed = self.client.get(url, {"episode": 7, "refresh": "1"})
        self.assertContains(refreshed, "Серия 7")
        self.assertContains(refreshed, "1-10 из 12")
        release, = refreshed.context["releases"].values()
        self.assertEqual(release["indexer"], "rutracker")
        self.assertEqual(release["rutracker_topic"], "6723300")
        self.assertEqual(release["season_match"], "matched")
        self.assertNotIn("episode_match", release)

    def test_plain_numbers_are_kept_when_they_are_part_of_the_anime_title(self):
        from .release_search import CatalogSearch

        scope = CatalogSearch.from_titles(("Моб Психо 100", "Mob Psycho 100"))
        self.assertEqual(scope.queries, ("Моб Психо 100", "Mob Psycho 100"))
        self.assertTrue(scope.matches("[Group] Mob.Psycho.100 1080p"))
        self.assertFalse(scope.matches("Mob Psycho 99"))

    def test_feed_description_adds_only_studios_from_the_audio_section(self):
        description = (
            "<p>Студия: AniDUB</p><b>Аудио:</b><br>#1 Русский, дубляж от Studio Band"
            "<br>#2 Русский, озвучка AniLibria<br><b>Субтитры:</b><br>Crunchyroll ENG DUB<br>AniStar"
        )
        self.upstream.return_value = torznab_response(ITEM.replace(
            "</item>", f"<description><![CDATA[{description}]]></description></item>",
        ))
        result = self.client.get("/player/", {"q": "fixture"})
        release = next(iter(result.context["releases"].values()))
        self.assertEqual(release["dub_names"], ["AniLibria", "StudioBand"])
        self.assertContains(result, "StudioBand")
        self.assertNotContains(result, "AniStar")

    @override_settings(RUTRACKER_DETAILS_PROXY_URL="http://solver.test/v1")
    def test_public_topic_description_is_cached_for_issued_releases_only(self):
        cache.clear()
        self.addCleanup(cache.clear)
        url = "https://rutracker.org/forum/viewtopic.php?t=6723300"
        topic_body = (
            '<div class="post_body"><div>Субтитры: Crunchyroll ENG DUB</div>'
            '<b>Аудио:</b><br>#1 Русский, Studio Band<br>#2 Русский, AniLibria'
            '<br>#3 Русский, AniPlague<br>Качество: 1080p</div>'
            '<div class="post_body">Аудио: Dream Cast</div>'
        )
        self.upstream.side_effect = [
            torznab_response(ITEM.replace("</item>", f"<comments>{url}</comments></item>")),
            HTTPError(url, 403, "", {}, BytesIO()),
            json_response({"status": "ok", "solution": {"status": 200, "url": url, "response": topic_body}}),
            json_response({"hash": INFO_HASH}),
        ]
        search = self.client.get("/player/", {"q": "fixture"})
        self.assertContains(search, "data-details-pending")
        self.assertNotContains(search, "StudioBand")
        release_id = next(iter(search.context["releases"]))
        endpoint = reverse("player-release-dubs")
        self.assertEqual(Client().post(endpoint, {"release": release_id}).status_code, 302)
        self.assertEqual(self.client.post(endpoint, {"release": ["a", "b", "c"]}).status_code, 400)
        response = self.client.post(endpoint, {"release": release_id})
        self.assertEqual(response.json()["releases"][release_id], {
            "available": True,
            "studios": [{"key": key, "label": label} for key, label in [
                ("anilibria", "AniLibria"), ("studio-bond", "StudioBand"), ("aniplague", "AniPlague"),
            ]],
        })
        self.assertEqual(json.loads(self.upstream.call_args.args[0].data)["url"], url)
        self.assertEqual(self.client.post(endpoint, {"release": release_id}).json(), response.json())
        self.assertEqual(self.upstream.call_count, 3)
        selection = self.client.post(reverse("player-select"), {"release": release_id, "dub": "aniplague"})
        self.assertRedirects(selection, reverse("player-files"), fetch_redirect_response=False)
        self.assertEqual(self.client.session["torrent"]["dub"], "aniplague")

    def test_topic_url_validation_and_plain_text_audio_heading(self):
        for url in (
            "http://rutracker.org/forum/viewtopic.php?t=1",
            "https://rutracker.org@example.test/forum/viewtopic.php?t=1",
            "https://rutracker.org:9000/forum/viewtopic.php?t=1",
            "https://rutracker.org/forum/index.php?t=1",
            "https://rutracker.org/forum/viewtopic.php?t=1&t=2",
        ):
            self.assertIsNone(rutracker_details.topic_id(url))
        self.assertEqual(dubs.description_studios("Аудио: Studio Band\nСубтитры: AniStar"), ["studio-bond"])
        self.assertIsNone(dubs.description_studios("<title>Checking your browser</title>", topic=True))

    def test_collection_selection_and_range_playback(self):
        client, files = self.prepare_player(FILES)
        self.assertContains(files, "01.mp4")
        self.assertContains(files, "02.mp4")
        self.assertEqual(client.get("/player/watch/5/").status_code, 404)
        watch = client.get("/player/watch/4/")
        url = reverse("player-stream", args=[watch.context["token"]])
        self.assertContains(watch, '<video controls playsinline')
        self.assertContains(watch, url)
        self.assertEqual(self.client.get(url).status_code, 404)
        other_session = self.client.session
        other_session["torrent"] = client.session["torrent"]
        other_session.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        upstream = UpstreamResponse(b"5678", 206, {
            "Accept-Ranges": "bytes", "Content-Range": "bytes 5-8/10", "Content-Length": "4",
        })
        self.upstream.side_effect = [upstream]
        response = client.get(url, HTTP_RANGE="bytes=5-8")
        request = self.upstream.call_args.args[0]
        self.assertEqual(urlsplit(request.full_url).path, "/stream/02.mp4")
        self.assertEqual(parse_qs(urlsplit(request.full_url).query)["index"], ["4"])
        self.assertEqual(request.get_header("Range"), "bytes=5-8")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Type"], "video/mp4")
        self.assertEqual(response["Content-Length"], "4")
        self.assertEqual(response["Content-Range"], "bytes 5-8/10")
        self.assertEqual(b"".join(response.streaming_content), b"5678")
        self.assertTrue(upstream.closed)

    def test_single_file_full_response_and_invalid_range(self):
        client, files = self.prepare_player(FILES[:1])
        self.assertContains(files, "01.mp4")
        watch = client.get("/player/watch/1/")
        url = reverse("player-stream", args=[watch.context["token"]])
        self.upstream.side_effect = [
            UpstreamResponse(b"0123456789", headers={"Content-Length": "10"}),
            UpstreamResponse(b"", headers={"Content-Length": "10", "Accept-Ranges": "bytes"}),
            HTTPError("http://torrserver.test/", 416, "", {"Content-Range": "bytes */10"}, BytesIO()),
        ]
        response = client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"0123456789")
        response = client.head(url)
        self.assertEqual(self.upstream.call_args.args[0].get_method(), "HEAD")
        self.assertEqual(response["Content-Length"], "10")
        self.assertEqual(response.content, b"")
        response = client.get(url, HTTP_RANGE="bytes=20-")
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Content-Range"], "bytes */10")

    def test_mkv_tracks_and_hls_remain_in_the_viewer_session(self):
        client, _ = self.prepare_player([{"id": 9, "path": "episode.mkv"}])
        watch = client.get("/player/watch/9/")
        self.assertContains(watch, "Звуковая дорожка")
        self.assertContains(watch, "Субтитры")
        token = watch.context["mkv"]
        tracks_url = reverse("player-mkv-tracks", args=[token])
        self.assertEqual(self.client.get(tracks_url).status_code, 404)

        self.upstream.side_effect = [json_response({"Tracks": [
            {"Type": "video", "Index": 0},
            {"Type": "audio", "Index": 1, "Title": "Dub", "Language": "rus"},
            {"Type": "audio", "Index": 2, "Title": "Original", "Language": "jpn"},
            {"Type": "subtitle", "Index": 3, "Language": "rus"},
        ]})]
        self.assertEqual(client.get(tracks_url).json()["audio"], [
            {"id": 1, "title": "Dub", "language": "rus"},
            {"id": 2, "title": "Original", "language": "jpn"},
        ])
        self.assertEqual(parse_qs(urlsplit(self.upstream.call_args.args[0].full_url).query), {"index": ["9"]})

        def master_response(request, *, timeout):
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["audio"], ["2"])
            self.assertEqual(params["index"], ["9"])
            task_path = f"/gst/{INFO_HASH}.{params['sid'][0]}/"
            return UpstreamResponse(
                (f'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,URI="{task_path}subs/3.m3u8"\n'
                 f"{task_path}video.m3u8?audio=2\n").encode(),
            )

        master_url = reverse("player-mkv-hls", args=[token, 2, "master.m3u8"])
        self.upstream.side_effect = master_response
        master = client.get(master_url)
        self.assertNotContains(master, "/gst/")
        subtitle_url = reverse("player-mkv-hls", args=[token, 2, "subs/3.m3u8"])
        self.assertContains(master, subtitle_url)
        self.assertContains(master, reverse("player-mkv-hls", args=[token, 2, "video.m3u8"]))
        task = parse_qs(urlsplit(self.upstream.call_args.args[0].full_url).query)["sid"][0]

        self.upstream.side_effect = [UpstreamResponse(b"WEBVTT\n", headers={"Content-Length": "7"})]
        subtitle_segment = reverse("player-mkv-hls", args=[token, 2, "subs/3/0.vtt"])
        response = client.get(subtitle_segment + "?audio=1")
        request = urlsplit(self.upstream.call_args.args[0].full_url)
        self.assertEqual(request.path, f"/gst/{INFO_HASH}.{task}/subs/3/0.vtt")
        self.assertEqual(parse_qs(request.query), {"audio": ["2"]})
        self.assertEqual(response["Content-Type"], "text/vtt; charset=utf-8")
        self.assertEqual(b"".join(response.streaming_content), b"WEBVTT\n")

        other_session = self.client.session
        other_session["torrent"] = client.session["torrent"]
        other_session.save()
        self.assertEqual(self.client.get(master_url).status_code, 404)
        self.assertEqual(client.get(reverse("player-mkv-hls", args=[token, 2, "heartbeat"])).status_code, 404)

    def test_mkv_retry_routes_to_a_fresh_pipeline_for_the_same_file_and_audio(self):
        client, _ = self.prepare_player([{"id": 9, "path": "episode.mkv"}])
        watch = client.get("/player/watch/9/")
        self.assertContains(watch, "Повторить с этого места")
        token = watch.context["mkv"]

        def url(asset, attempt=0):
            route = {"token": token, "audio": 2, "asset": asset}
            if attempt:
                route["attempt"] = attempt
            return reverse("player-mkv-hls", kwargs=route)

        sessions = []

        def master_response(request, *, timeout):
            self.assertEqual(timeout, 35)
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["index"], ["9"])
            self.assertEqual(params["audio"], ["2"])
            sessions.append(params["sid"][0])
            return UpstreamResponse(f"#EXTM3U\n/gst/{INFO_HASH}.{sessions[-1]}/video.m3u8\n".encode())

        self.upstream.side_effect = master_response
        self.assertContains(client.get(url("master.m3u8")), url("video.m3u8"))
        self.assertContains(client.get(url("master.m3u8", 1)), url("video.m3u8", 1))
        self.assertNotEqual(sessions[0], sessions[1])
        self.assertEqual(client.get(url("master.m3u8", 10000)).status_code, 404)
        self.assertEqual(self.client.get(url("master.m3u8", 1)).status_code, 404)
        self.upstream.side_effect = [UpstreamResponse(b"segment")]
        fragment = client.get(url("seg/4.m4s", 1))
        request = urlsplit(self.upstream.call_args.args[0].full_url)
        self.assertEqual(request.path, f"/gst/{INFO_HASH}.{sessions[1]}/seg/4.m4s")
        self.assertEqual(self.upstream.call_args.kwargs["timeout"], 30)
        self.assertEqual(b"".join(fragment.streaming_content), b"segment")

    def test_mka_is_selected_for_its_own_episode_and_protected_by_the_viewer_token(self):
        client, _ = self.prepare_player([
            {"id": 9, "path": "Show/Show - 01 [1080p].mkv"},
            {"id": 10, "path": "Show/Show - 02 [1080p].mkv"},
            {"id": 19, "path": "Show/Audio [NDA Studio]/Show - 01 [1080p].NDA.mka"},
            {"id": 20, "path": "Show/Audio [NDA Studio]/Show - 02 [1080p].NDA.mka"},
            {"id": 21, "path": "Show/Audio/03.mka"},
        ])
        tokens = {}
        for video_id, audio_id in ((9, 19), (10, 20)):
            watch = client.get(reverse("player-watch", args=[video_id]))
            tokens[video_id] = watch.context["mkv"]
            self.upstream.side_effect = [json_response({"Tracks": [{"Type": "audio", "Index": 1}]})]
            url = reverse("player-mkv-tracks", args=[tokens[video_id]])
            self.assertEqual(client.get(url).json()["audio"], [
                {"id": 1, "title": None, "language": None},
                {"id": f"mka-{audio_id}", "title": "NDA Studio (MKA)", "dubs": ["nda-studio"]},
            ])

        def route(track, asset):
            return reverse("player-mkv-hls", args=[tokens[9], track, asset])

        self.assertEqual(client.get(route("mka-20", "master.m3u8")).status_code, 404)
        self.assertEqual(self.client.get(route("mka-19", "master.m3u8")).status_code, 404)

        def master_response(request, *, timeout):
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["audioFile"], ["19"])
            self.assertEqual(timeout, 85)
            self.assertEqual(params["audio"], ["0"])
            self.assertEqual(params["index"], ["9"])
            task = f"{INFO_HASH}.{params['sid'][0]}"
            return UpstreamResponse(f"#EXTM3U\n/gst/{task}/video.m3u8\n".encode())

        self.upstream.side_effect = master_response
        master = client.get(route("mka-19", "master.m3u8") + "?audioFile=20")
        self.assertContains(master, route("mka-19", "video.m3u8"))
        self.upstream.side_effect = [UpstreamResponse(b"segment")]
        segment = client.get(route("mka-19", "seg/6.m4s"))
        url = urlsplit(self.upstream.call_args.args[0].full_url)
        self.assertIn("-mka-19/seg/6.m4s", url.path)
        self.assertEqual(parse_qs(url.query), {"audio": ["0"]})
        self.assertEqual(self.upstream.call_args.kwargs["timeout"], 65)
        self.assertEqual(b"".join(segment.streaming_content), b"segment")

    @override_settings(JACRED_API_KEY="")
    def test_search_without_key_and_empty_results(self):
        self.upstream.return_value = torznab_response()
        self.assertContains(self.client.get("/player/?q=test"), "Подходящих раздач не найдено.")
        self.assertIsNone(self.upstream.call_args.args[0].get_header("X-api-key"))

    def test_reports_authentication_and_service_failures(self):
        self.upstream.side_effect = [
            HTTPError("http://jacred.test/", 401, "", {}, BytesIO()),
            UpstreamResponse(b'<error code="100" description="Invalid API key" />'),
            URLError("offline"),
            UpstreamResponse(b"<broken"),
        ]
        for _ in range(2):
            self.assertContains(self.client.get("/player/?q=test"), "Проверьте ключ JACRED_API_KEY")
        for _ in range(2):
            self.assertContains(self.client.get("/player/?q=test"), "JacRed не выполнил запрос")

    def test_rejects_unissued_release(self):
        self.assertEqual(self.client.post("/player/select/", {"release": MAGNET}).status_code, 400)
        self.upstream.assert_not_called()

    def test_only_magnets_are_offered_from_a_feed(self):
        self.upstream.return_value = torznab_response(
            f'<item><title>Magnet from link</title><link>{escape(MAGNET)}</link></item>'
            f'<item><title>Magnet from attribute</title>'
            f'<torznab:attr name="magneturl" value="{escape(MAGNET)}" /></item>'
            '<item><title>External URL</title><link>http://elsewhere.test/file</link></item>'
        )
        response = self.client.get("/player/?q=test")
        self.assertContains(response, "Magnet from link")
        self.assertContains(response, "Magnet from attribute")
        self.assertNotContains(response, "External URL")

    @override_settings(
        KNABEN_SEARCH_URL="https://knaben.test/v2/search", SHIKIMORI_URL="https://shikimori.test",
    )
    def test_live_search_uses_original_title_and_deduplicates(self):
        query = "Монолог фармацевта"
        alias = "Kusuriya no Hitorigoto"
        base32_hash = b32encode(bytes.fromhex(INFO_HASH)).decode()

        def upstream(request, *, timeout):
            url = urlsplit(request.full_url)
            params = parse_qs(url.query)
            if url.hostname == "shikimori.test":
                self.assertEqual(params["search"], [query])
                return json_response([{"russian": query, "name": alias}])
            if url.hostname == "knaben.test":
                self.assertEqual(url.path, "/v2/search")
                if params["q"] == [query]:
                    return json_response({"hits": []})
                self.assertEqual(params["q"], [alias])
                return json_response({"hits": [
                    {"title": "Live result", "tracker": "Fixture", "seeders": 4,
                     "magnetUrl": f"magnet:?xt=urn:btih:{base32_hash}"},
                    {"title": "Invalid link", "magnetUrl": "https://elsewhere.test/file"},
                ]})
            return torznab_response(ITEM if params["q"] == [alias] else "")

        self.upstream.side_effect = upstream
        response = self.client.get("/player/", {"q": query})
        self.assertContains(response, "Live result")
        self.assertNotContains(response, "Тестовый сборник")
        self.assertNotContains(response, "Invalid link")
        self.assertEqual(len(response.context["releases"]), 1)

    @override_settings(KNABEN_SEARCH_URL="https://knaben.test/v2/search")
    def test_live_search_preserves_local_results_when_knaben_fails(self):
        def upstream(request, *, timeout):
            if urlsplit(request.full_url).hostname == "knaben.test":
                raise URLError("offline")
            return torznab_response(ITEM)

        self.upstream.side_effect = upstream
        response = self.client.get("/player/?q=fixture")
        self.assertContains(response, "Тестовый сборник")
        self.assertContains(response, "Результаты могут быть неполными")

    @override_settings(KNABEN_SEARCH_URL="https://knaben.test/v2/search")
    def test_full_live_page_leaves_room_for_local_results(self):
        def upstream(request, *, timeout):
            if urlsplit(request.full_url).hostname == "knaben.test":
                return json_response({"hits": [
                    {"title": f"Live {index}", "magnetUrl": f"magnet:?xt=urn:btih:{index:040x}"}
                    for index in range(50)
                ]})
            return torznab_response(ITEM)

        self.upstream.side_effect = upstream
        response = self.client.get("/player/?q=fixture")
        self.assertContains(response, "Тестовый сборник")
        self.assertEqual(len(response.context["releases"]), 50)
