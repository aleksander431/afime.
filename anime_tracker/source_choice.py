"""Rank candidates for a one-click launch, preserving manual search results."""
import re

from . import media_services, release_search
from .models import ReleaseFileMapping

CODECS = {
    "h264": re.compile(r"[hx][ .-]?264|avc", re.I),
    "h265": re.compile(r"[hx][ .-]?265|hevc", re.I),
    "av1": re.compile(r"av1", re.I),
}


def candidates(user, viewing, releases, prefs, studio):
    used = set(ReleaseFileMapping.objects.filter(
        state__user=user, state__anime_id=viewing["id"], episodeprogress__last_played_at__isnull=False,
        episodeprogress__playback_sequence__gt=0,
    ).values_list("info_hash", flat=True))
    ranked = []
    for key, release in releases.items():
        title = release["title"]
        episode = release_search.episode_rank(title, viewing["episode"])
        if episode == 2 or release.get("season_match") in ("other", "unknown") or release.get("seeders") == 0:
            continue
        if studio and studio not in release["dubs"]:
            continue
        info_hash = media_services.magnet_info_hash(release["link"])
        quality = release.get("quality")
        if quality == "4k":
            quality = "2160p"
        ranked.append(((
            info_hash not in used, episode,
            bool(not studio and prefs.last_studio and prefs.last_studio not in release["dubs"]),
            bool(prefs.quality and quality != prefs.quality),
            bool(prefs.codec and not CODECS[prefs.codec].search(title)),
            -(release.get("seeders") or 0),
        ), key))
    ranked.sort(key=lambda item: item[0])
    return [key for _, key in ranked[:3]]
