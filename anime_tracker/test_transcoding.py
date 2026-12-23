import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from django.core.cache import cache
from django.http import Http404
from django.test import SimpleTestCase

from . import transcoding as t


class QualityTests(SimpleTestCase):
    def test_native_height_is_a_hard_limit_even_in_auto(self):
        for h, top in [(1080, 1080), (1439, 1080), (1440, 1440), (2159, 1440), (2160, 2160), (4320, 2160)]:
            info = {"width": 3840, "height": h}
            self.assertEqual(max(t.levels(info)), top)
            auto = t.master(info, "auto")
            for level in t.RATES:
                self.assertEqual(f"{level}.m3u8" in auto.splitlines(), level <= h)
        with self.assertRaises(Http404):
            t.master({"width": 1280, "height": 720}, "1440")

    @patch("anime_tracker.transcoding.mkv_player.load_token", return_value=("hash", 1, "viewer", []))
    @patch("anime_tracker.transcoding.mkv_player.serve_hls")
    def test_original_subtitles_remain_scoped_to_player(self, serve, _load):
        serve.return_value.status_code = 200
        serve.return_value.content = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="text",URI="subs/1.m3u8"'
        lines = t.subtitle_lines(None, "signed", "0", {"subtitles": True})
        master = t.master({"height": 720, "width": 1280}, "720", lines)
        self.assertIn('SUBTITLES="subs"', master)
        self.assertIn('/player/mkv/signed/0/subs/1.m3u8', master)

    @patch("anime_tracker.transcoding.probe", return_value={"duration": 12, "video": 0})
    @patch("anime_tracker.transcoding.subprocess.check_output", return_value=b"jpeg")
    def test_frame_cache_and_limits(self, run, probe):
        cache.delete("frame:sample:1:5")
        self.addCleanup(cache.delete, "frame:sample:1:5")
        for _ in range(2):
            self.assertEqual(t.preview("sample", 1, 5).content, b"jpeg")
        for second in (2, 15):
            with self.assertRaises(Http404):
                t.preview("sample", 1, second)
        run.assert_called_once()
        with patch.object(t, "guest_media", side_effect=Http404):
            response = self.client.get("/player/quality/file/guest.revoked/0/preview/5.jpg")
            self.assertEqual(response.status_code, 404)

    @patch("anime_tracker.transcoding.subprocess.check_output", return_value=b"ts")
    def test_cast_profile_matches_advertised_audio_and_video(self, run):
        info = dict(width=1920, height=1080, audio=[1], video=0, cast=True, cast_audio=True, fps=60)
        self.assertIn('CODECS="avc1.640029,mp4a.40.2"', t.master(info, "720"))
        self.assertNotIn("mp4a", t.master(dict(info, cast_audio=False), "720"))
        self.assertNotIn("CODECS", t.master(dict(info, cast=False), "720"))
        for hardware in (False, True):
            t.encode(("abc", 1, []), info, "0", 720, 6, hardware)
            args = run.call_args.args[0]
            for key, value in (("-level:v", "41"), ("-b:v", "2500k"), ("-profile:a", "aac_low"),
                               ("-r", "30"), ("-output_ts_offset", "6")):
                self.assertEqual(args[args.index(key) + 1], value)

    @patch("anime_tracker.transcoding.subprocess.check_output", return_value=b"ts")
    def test_cast_retry_preserves_resolution_and_reduces_bitrate(self, run):
        info = dict(width=3840, height=2160, video=0, audio=[1], cast=True, cast_audio=True)
        for height in (1080, 1440, 2160):
            low = dict(info, cast_low=True)
            rate = t.video_rate(low, height)
            self.assertLess(rate, t.video_rate(info, height))
            master = t.master(low, str(height))
            self.assertIn(f"BANDWIDTH={rate * 1200 + 192000}", master)
            self.assertIn(f"{height}.m3u8", master)
            self.assertNotIn("720.m3u8", master)
            t.encode(("abc", 1, []), low, "0", height, 0, False)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-b:v") + 1], f"{rate}k")
            self.assertIn(f":{height},", args[args.index("-vf") + 1])

    def test_fractional_final_segment(self):
        self.assertIn("#EXTINF:0.250000,\n720-2.ts\n#EXT-X-ENDLIST", t.playlist(12.25, 720))
        self.assertNotIn("720-2.ts", t.playlist(12, 720))

    @patch("anime_tracker.transcoding.subprocess.check_output", return_value=b"ts")
    def test_audio_indexes_mka_and_start_time(self, run):
        info = {"width": 1920, "height": 1080, "video": 0, "audio": [1, 2]}
        source = ("abc", 1, [{"id": "mka-4"}])
        t.encode(source, info, "1", 720, 12, False)
        command = run.call_args.args[0]
        self.assertIn("0:a:1", command)
        self.assertEqual(command[command.index("-ss")+1], "12")
        self.assertEqual(command[command.index("-output_ts_offset")+1], "12")
        t.encode(source, info, "mka-4", 1080, 0, True)
        command = run.call_args.args[0]
        self.assertIn("1:a:0", command)
        self.assertIn("h264_vaapi", command)
        self.assertIn(t.url("abc", 4), command)

    @patch("anime_tracker.transcoding.gpu", return_value=True)
    @patch("anime_tracker.transcoding.encode", side_effect=[subprocess.CalledProcessError(1, "ffmpeg"), b"ok"])
    def test_cpu_fallback_and_metrics(self, run, _gpu):
        cache.delete("vaapi-cooldown")
        self.addCleanup(cache.delete, "vaapi-cooldown")
        self.addCleanup(t.sessions.clear)
        info = {"duration": 13, "bitrate": 40000000}
        response = t.segment(("abc", 1, []), info, "0", 720, 6, "viewer")
        self.assertEqual(b"".join(response.streaming_content), b"ok")
        self.assertEqual([call.args[-1] for call in run.call_args_list], [True, False])
        self.assertFalse(t.metrics()["sessions"][-1]["gpu"])


class SegmentSharingTests(SimpleTestCase):
    def setUp(self):
        self.pool = t.SegmentPool(64)
        self.enterContext(patch.object(t, "segments", self.pool))
        self.enterContext(patch.object(t, "gpu", return_value=False))
        self.encoder = self.enterContext(patch.object(t, "encode", return_value=b"video"))
        self.addCleanup(t.sessions.clear)

    def fetch(self, viewer="one", source="abc", index=1, audio="0", height=720, start=0):
        response = t.segment((source, index, []), {"bitrate": 1, "duration": 20}, audio, height, start, viewer)
        try:
            return b"".join(response.streaming_content)
        finally:
            response.close()

    def test_independent_readers_and_distinct_encodings(self):
        self.assertEqual(self.fetch(), b"video")
        self.assertEqual(self.fetch("two"), b"video")
        self.assertEqual(len(t.sessions), 2)
        for args in (dict(source="def"), dict(index=2), dict(audio="1"), dict(audio="mka-4"),
                     dict(height=360), dict(start=6)):
            self.fetch(**args)
        self.assertEqual(self.encoder.call_count, 7)
        self.assertEqual(self.pool.stats()["hits"], 1)

    def test_join_without_spending_another_slot(self):
        started, finish = Event(), Event()

        def delayed(*args):
            started.set()
            self.assertTrue(finish.wait(5))
            return b"shared"

        self.encoder.side_effect = delayed
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.fetch)
            try:
                self.assertTrue(started.wait(3))
                second = pool.submit(self.fetch, "two")
                deadline = monotonic() + 3
                while not self.pool.stats()["joined"] and monotonic() < deadline:
                    sleep(.01)
                self.assertEqual(self.pool.stats()["joined"], 1)
            finally:
                finish.set()
            self.assertEqual(first.result(), b"shared")
            self.assertEqual(second.result(), b"shared")
        self.encoder.assert_called_once()

    def test_expiry_eviction_and_zero_budget(self):
        self.pool.limit = 5
        with patch("anime_tracker.segment_pool.monotonic", return_value=1):
            self.fetch()
            self.fetch(start=6)
            self.fetch()
            self.assertEqual(self.pool.stats()["bytes"], 5)
        with patch("anime_tracker.segment_pool.monotonic", return_value=32):
            self.fetch()
        self.assertEqual(self.encoder.call_count, 4)
        disabled = t.SegmentPool(0)
        with patch.object(t, "segments", disabled):
            self.fetch()
            self.fetch()
        self.assertEqual(disabled.stats()["bytes"], 0)
        self.assertEqual(self.encoder.call_count, 6)

    def test_preview_yields_to_playback_but_cached_frame_is_available(self):
        key = "frame:other:1:0"
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        with patch.object(t, "LIMIT", 1), patch.object(t, "probe") as probe:
            def busy():
                self.assertEqual(t.preview("other", 1, 0).status_code, 204)
                cache.set(key, b"frame", 10)
                self.assertEqual(t.preview("other", 1, 0).content, b"frame")
                return b"video", False, 1

            self.pool.get("active", busy)
            probe.assert_not_called()

    def test_timeout_and_overload_do_not_poison_cache(self):
        self.encoder.side_effect = [subprocess.TimeoutExpired("ffmpeg", 24), b"ok"]
        with self.assertRaises(subprocess.TimeoutExpired):
            self.fetch()
        with patch.object(t.slots, "acquire", return_value=False):
            response = t.segment(("abc", 1, []), {}, "0", 720, 0, "viewer")
            self.assertEqual(response.status_code, 503)
        self.assertEqual(self.fetch(), b"ok")
        self.assertEqual(self.pool.stats()["failures"], 2)
        self.assertEqual(self.pool.stats()["pending"], 0)

    def test_revoked_access_checked_before_cache(self):
        self.fetch()
        with patch.object(t, "guest_media", side_effect=Http404) as guest:
            response = self.client.get("/player/quality/file/guest.revoked/0/720/720-0.ts")
            self.assertEqual(response.status_code, 404)
            guest.assert_called_once()
        self.assertEqual(self.pool.stats()["hits"], 0)
