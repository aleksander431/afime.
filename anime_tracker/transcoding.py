"""Stateless, seekable HLS. Encode only requested segments, never the whole release."""
from fractions import Fraction
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode

from django.conf import settings

from django.core.cache import cache
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from . import mkv_player, monitoring, player
from .segment_pool import SegmentPool
from .room_access import guest_media, protect_stream

RATES = {360: 1000, 480: 2000, 720: 4000, 1080: 8000, 1440: 14000, 2160: 25000}
CAST_RATES = {360: 800, 480: 1400, 720: 2500, 1080: 5000}
CAST_LOW_RATES = {1080: 2500, 1440: 5000, 2160: 9000}
SECONDS = 6
DEVICE = "/dev/dri/renderD128"
LIMIT = settings.TRANSCODE_LIMIT
segments = SegmentPool(settings.SEGMENT_CACHE_MB * 1024 * 1024)
slots = threading.BoundedSemaphore(LIMIT)
probes = threading.BoundedSemaphore(2)
lock = threading.Lock()
sessions = {}
INPUT = ["-protocol_whitelist", "http,https,tcp,tls", "-format_whitelist",
         "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,avi,mpegts,mpeg,flv,asf", "-rw_timeout", "12000000"]


def url(info_hash, index):
    query = urlencode({"link": info_hash, "index": index, "play": ""})
    return f"{settings.TORRSERVER_URL}/stream/video?{query}"


def probe(info_hash, index):
    key = f"video-info:{info_hash}:{index}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    if not probes.acquire(timeout=2):
        raise TimeoutError
    try:
        output = subprocess.check_output([
            "ffprobe", "-v", "error", *INPUT, "-show_entries",
            "format=duration,bit_rate:stream=index,codec_type,width,height,pix_fmt,codec_name,avg_frame_rate:stream_disposition=attached_pic",
            "-of", "json", url(info_hash, index),
        ], timeout=22, stderr=subprocess.DEVNULL)
        raw = json.loads(output)
        streams = raw["streams"]
        video = next((v for v in streams if v["codec_type"] == "video"
                      and not v.get("disposition", {}).get("attached_pic")), None)
        duration = float(raw["format"]["duration"])
        if not video or not 0 < duration <= 86400:
            raise ValueError
        try:
            fps = Fraction(video.get("avg_frame_rate", "0"))
        except (ValueError, ZeroDivisionError):
            fps = 0
        result = dict(fps=float(fps), width=int(video["width"]), height=int(video["height"]), duration=duration,
                      bitrate=int(raw["format"].get("bit_rate") or 0), video=video["index"],
                      decode=video.get("codec_name") in {"h264", "hevc", "vp9"}
                      and video.get("pix_fmt") in {"yuv420p", "yuv420p10le"}
                      and not (video.get("codec_name") == "h264" and video.get("pix_fmt") == "yuv420p10le"),
                      subtitles=any(s["codec_type"] == "subtitle" for s in streams),
                      audio=[s["index"] for s in streams if s["codec_type"] == "audio"])
        cache.set(key, result, 3600)
        return result
    finally:
        probes.release()


def output_width(info, height):
    return max(2, int(info["width"] * height / info["height"]) // 2 * 2)


def levels(info):
    return [h for h in RATES if h <= info["height"] and info["width"] >= 2]


def subtitle_lines(request, token, audio, info):
    if not info.get("subtitles") or not token:
        return []
    prefix = reverse("player-mkv-hls", args=[token, audio, "video.m3u8"])
    response = mkv_player.serve_hls(request, mkv_player.load_token(request, token), audio, "master.m3u8", prefix)
    if response.status_code != 200:
        return []
    lines = []
    for line in response.content.decode().splitlines():
        if line.startswith("#EXT-X-MEDIA:") and "TYPE=SUBTITLES" in line:
            match = re.search(r'URI="(?:[^"]*/)?subs/([0-9]+)\.m3u8"', line)
            if match:
                target = prefix.removesuffix("video.m3u8") + "subs/" + match[1] + ".m3u8"
                line = line.replace(match[0], f'URI="{target}"')
                lines.append(re.sub(r'GROUP-ID="[^"]*"', 'GROUP-ID="subs"', line))
    return lines


def video_rate(info, height):
    if info.get("cast_low"):
        return CAST_LOW_RATES[height]
    return CAST_RATES[height] if cast_profile(info, height) else RATES[height]


def cast_profile(info, height):
    # Keep the advertised AVC level within its macroblock limit at 30 fps.
    return info.get("cast") and height in CAST_RATES and output_width(info, height) <= 1920


def master(info, quality, subtitles=()):
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-INDEPENDENT-SEGMENTS"]
    lines.extend(subtitles)
    group = ',SUBTITLES="subs"' if subtitles else ""
    for h in levels(info):
        if quality in ("auto", str(h)):
            width = output_width(info, h)
            rate, codecs = video_rate(info, h), ""
            if cast_profile(info, h):
                audio = ",mp4a.40.2" if info.get("cast_audio") else ""
                codecs = f',CODECS="avc1.640029{audio}"'
            lines.extend([f"#EXT-X-STREAM-INF:BANDWIDTH={rate*1200 + 192000},RESOLUTION={width}x{h}{group}{codecs}",
                          f"{h}.m3u8"])
    if len(lines) == 3 + len(subtitles):
        raise Http404
    return "\n".join(lines) + "\n"


def playlist(duration, height):
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SECONDS}",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-MEDIA-SEQUENCE:0"]
    for n in range(math.ceil(duration / SECONDS)):
        length = min(SECONDS, duration - n * SECONDS)
        lines.extend([f"#EXTINF:{length:.6f},", f"{height}-{n}.ts"])
    return "\n".join([*lines, "#EXT-X-ENDLIST", ""])


@lru_cache(maxsize=1)
def gpu():
    if not os.access(DEVICE, os.R_OK | os.W_OK):
        return False
    try:
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-vaapi_device", DEVICE,
            "-f", "lavfi", "-i", "color=size=320x180", "-frames:v", "1",
            "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-",
        ], check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def encode(source, info, audio, height, start, hardware):
    info_hash, index, _ = source
    args = ["ffmpeg", "-nostdin", "-v", "error"]
    if hardware:
        args += ["-init_hw_device", f"vaapi=afime:{DEVICE}", "-filter_hw_device", "afime"]

    def read(file):
        return [*INPUT, "-ss", str(start), "-threads", "2", "-i", url(info_hash, file)]

    decode = hardware and info.get("decode")
    if decode:
        args += ["-hwaccel", "vaapi", "-hwaccel_device", "afime", "-hwaccel_output_format", "vaapi"]
    args += read(index)
    if audio.startswith("mka-"):
        args += read(audio[4:])
        audio_map = ["-map", "1:a:0"]
    elif info["audio"]:
        track = int(audio)
        if track >= len(info["audio"]):
            raise Http404
        audio_map = ["-map", f"0:a:{track}"]
    else:
        audio_map = []
    args += ["-map", f"0:{info['video']}", *audio_map, "-t", str(SECONDS), "-sn", "-dn"]
    if hardware:
        width = output_width(info, height)
        upload = "" if decode else "format=nv12,hwupload,"
        args += ["-vf", f"{upload}scale_vaapi=w={width}:h={height}:format=nv12", "-c:v", "h264_vaapi"]
    else:
        args += ["-vf", f"scale={output_width(info, height)}:{height},format=yuv420p", "-c:v", "libx264",
                 "-preset", "veryfast", "-threads", "3"]
    rate = video_rate(info, height)
    if cast_profile(info, height):
        if audio_map:
            # Each independent AAC encoder inserts one 1024-sample priming frame.
            args += ["-af", "aresample=48000,asetpts=PTS-STARTPTS+1024"]
        if not 0 < info.get("fps", 0) <= 30:
            args += ["-r", "30"]
        args += ["-profile:v", "high", "-level:v", "41", "-g", "48",
                 "-refs", "2", "-profile:a", "aac_low", "-mpegts_flags", "+resend_headers"]
    args += ["-b:v", f"{rate}k", "-maxrate", f"{rate}k", "-bufsize", f"{rate*2}k",
             "-bf", "0", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "160k",
             "-output_ts_offset", str(start), "-muxdelay", "0", "-f", "mpegts", "pipe:1"]
    data = subprocess.check_output(args, timeout=24, stderr=subprocess.DEVNULL)
    if not data:
        raise ValueError
    return data


def encode_segment(source, info, audio, height, start):
    if not slots.acquire(timeout=3):
        return None
    try:
        hardware = gpu() and not cache.get("vaapi-cooldown")
        begin = monotonic()
        try:
            data = encode(source, info, audio, height, start, hardware)
        except (subprocess.CalledProcessError, ValueError):
            if not hardware:
                raise
            monitoring.record("fallback")
            cache.set("vaapi-cooldown", True, 60)
            hardware = False
            data = encode(source, info, audio, height, start, False)
        elapsed = monotonic() - begin
        duration = min(SECONDS, info["duration"] - start)
        return data, hardware, round(duration / max(.001, elapsed), 2)
    finally:
        slots.release()


def segment(source, info, audio, height, start, viewer):
    # The torrent identifies immutable contents, including external audio file indexes.
    key = (settings.TORRSERVER_URL, source[0], source[1], audio, height, start, video_rate(info, height), SECONDS, bool(info.get("cast")))
    result = segments.get(key, lambda: encode_segment(source, info, audio, height, start))
    if result is None:
        monitoring.record("busy")
        response = HttpResponse(status=503, headers={"Retry-After": "3"})
        response.cast_encoder = "busy"
        return response
    data, hardware, speed = result
    duration = min(SECONDS, info["duration"] - start)
    viewer = sha256(viewer.encode()).digest()
    with lock:
        now = monotonic()
        for key in list(sessions):
            if now - sessions[key]["at"] > 60:
                del sessions[key]
        sessions[viewer] = dict(at=now, height=height, input=info["bitrate"], gpu=hardware,
                                speed=speed, output=round(len(data)*8/duration))
    response = FileResponse(io.BytesIO(data), content_type="video/mp2t")
    response.cast_encoder = "vaapi" if hardware else "cpu"
    return response


def metrics():
    with lock:
        live = [dict(v) for v in sessions.values() if monotonic() - v["at"] < 45]
    busy = gpu_busy()
    return dict(vaapi=gpu() and not cache.get("vaapi-cooldown"), busy=busy, limit=LIMIT, sessions=live, segments=segments.stats())


preview_slot = threading.BoundedSemaphore(1)


def preview(info_hash, index, second):
    if second % 5 or second >= 86400:
        raise Http404
    key = f"frame:{info_hash}:{index}:{second}"
    frame = cache.get(key)
    if frame is None:
        if segments.stats()["pending"] >= LIMIT or not preview_slot.acquire(blocking=False):
            return HttpResponse(status=204)
        try:
            info = probe(info_hash, index)
            if second >= info["duration"]:
                raise Http404
            frame = subprocess.check_output([
                "ffmpeg", "-nostdin", "-v", "error", *INPUT, "-ss", str(second),
                "-threads", "1", "-i", url(info_hash, index), "-map", f"0:{info['video']}",
                "-frames:v", "1", "-vf", "scale=192:-2", "-threads", "1",
                "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
            ], timeout=5, stderr=subprocess.DEVNULL)
            if not frame or len(frame) > 100_000:
                return HttpResponse(status=204)
            cache.set(key, frame, 300)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration, TypeError):
            return HttpResponse(status=204)
        finally:
            preview_slot.release()
    return HttpResponse(frame, content_type="image/jpeg")


@never_cache
@require_safe
def media(request, kind, token, audio, asset):
    if kind == "mkv":
        info_hash, index, _, external = mkv_player.load_token(request, token)
    elif kind == "file":
        external = []
        if token.startswith("guest."):
            room, _ = guest_media(request, token, "stream")
            info_hash, index = room.info_hash, room.file_index
        else:
            if not request.user.is_authenticated and not request.session.get("torrent"):
                raise Http404
            info_hash, index, _, _ = player.load_stream_token(request, token)
    else:
        raise Http404
    match = re.fullmatch(r"preview/([0-9]{1,5})[.]jpg", asset)
    if match and audio == "0":
        return preview(info_hash, index, int(match[1]))
    return serve(request, (info_hash, index, external), audio, asset, token, token if kind == "mkv" else None)


def serve(request, source, audio, asset, viewer, mkv_token=None, *, cast=False):
    if not re.fullmatch(r"[0-9]{1,4}", audio) and not (
        re.fullmatch(r"mka-[0-9]+", audio) and any(t["id"] == audio for t in source[2])
    ):
        raise Http404
    low = cast and asset.startswith("low")
    if low:
        asset = asset[3:]
        if asset.partition("/")[0] not in map(str, CAST_LOW_RATES):
            raise Http404
    match = re.fullmatch(r"(auto|[0-9]{3,4})/([0-9]{3,4})(?:\.m3u8|-([0-9]{1,5})\.ts)", asset)
    root = re.fullmatch(r"(auto|[0-9]{3,4})/master\.m3u8", asset)
    if not (match or root or asset == "info"):
        raise Http404
    try:
        if not shutil.which("ffmpeg"):
            raise FileNotFoundError
        info = probe(*source[:2])
        if cast:
            info = dict(info, cast=True, cast_low=low, cast_audio=bool(info.get("audio") or audio.startswith("mka-")))
        if asset == "info":
            return JsonResponse({"levels": {h: RATES[h] for h in levels(info)}, "height": info["height"]})
        if root:
            if root[1] != "auto" and root[1] not in map(str, levels(info)):
                raise Http404
            text = master(info, root[1], subtitle_lines(request, mkv_token, audio, info))
        else:
            height = int(match[2])
            if height not in levels(info) or match[1] not in ("auto", str(height)):
                raise Http404
            if match[3] is not None:
                start = int(match[3]) * SECONDS
                if start >= info["duration"]:
                    raise Http404
                response = segment(source, info, audio, height, start, viewer)
                return protect_stream(request, response) if response.streaming else response
            text = playlist(info["duration"], height)
        return HttpResponse(text, content_type=mkv_player.PLAYLIST_TYPE)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        monitoring.record("hls")
        response = HttpResponse("Не удалось подготовить видео. Выберите оригинал.", status=503)
        response.cast_encoder = "error"
        return response


def gpu_busy():
    try:
        busy = int(Path("/sys/class/drm/renderD128/device/gpu_busy_percent").read_text())
    except (OSError, ValueError):
        return None
    return busy if 0 <= busy <= 100 else None
