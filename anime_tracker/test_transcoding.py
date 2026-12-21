import subprocess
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
