import re
from html.parser import HTMLParser


STUDIOS = {
    "anilibria": ("AniLibria", r"ani[ ._-]?libria(?:\.tv)?"),
    "aniliberty": ("AniLiberty", r"ani[ ._-]?liberty"),
    "dreamcast": ("Dream Cast", r"dream[ ._-]?cast"),
    "anistar": ("AniStar", r"ani[ ._-]?star"),
    "anidub": ("AniDUB", r"ani[ ._-]?dub"),
    "animevost": ("AnimeVost", r"anime[ ._-]?vost"),
    "animaunt": ("AniMaunt", r"ani[ ._-]?maunt"),
    "studio-bond": ("StudioBand", r"studio[ ._-]?band"),
    "aniplague": ("AniPlague", r"ani[ ._-]?plague"),
    "shikigami": ("Shikigami", r"shikigami"),
    "amazing": ("Amazing Dubbing", r"amazing[ ._-]?dubbing"),
    "deep": ("DEEP", r"DEEP"),
    "nda-studio": ("NDA Studio", r"nda[ ._-]+studio"),
    "silverage": ("Silver AniAge", r"silver[ ._-]?ani[ ._-]?age"),
    "anything": ("Anything Group", r"anything[ ._-]?group"),
    "crunchyroll": ("Crunchyroll", r"crunchyroll[ ._-]+(?:eng[ ._-]+)?dub"),
}
PATTERNS = {
    key: re.compile(rf"(?<![a-zа-яё0-9])(?:{pattern})(?![a-zа-яё0-9])", 0 if key == "deep" else re.I)
    for key, (_, pattern) in STUDIOS.items()
}
QUALITY = re.compile(r"(?<![a-zA-Z0-9])(2160p|1440p|1080p|720p|480p|4k)(?![a-zA-Z0-9])", re.I)
AUDIO_HEADING = re.compile(
    r"^(?:аудио(?:дорожк[аи])?|звук(?:овые дорожки|овая дорожка)?|дорожк[аи]|"
    r"озвучк[аи]|(?:русск(?:ая|ие) )?перевод(?:ы)?|audio(?: tracks?)?|dubs?|dub tracks?)"
    r"(?:\s*(?:#|№)?\s*\d{1,2})?\s*[:：–—-]?", re.I,
)
OTHER_HEADING = re.compile(
    r"^(?:субтитры|сабы|видео(?:дорожка)?|кодек|качество|формат|описание|студия|"
    r"производство|скриншоты|содержание|роли|комментарии|трейлер|"
    r"subtitles?|video|screenshots?|description|quality|studio(?=\s*:))\b", re.I,
)
LINE_TAGS = {"div", "p", "br", "li", "tr", "td", "h1", "h2", "h3", "h4", "hr"}


class DescriptionText(HTMLParser):
    def __init__(self, topic=False):
        super().__init__(convert_charrefs=True)
        self.topic = topic
        self.post_tag = ""
        self.post_depth = 0
        self.finished = False
        self.ignored = ""
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if self.finished:
            return
        if self.topic:
            if not self.post_tag:
                classes = (dict(attrs).get("class") or "").split()
                if {"post_body", "postbody"}.intersection(classes):
                    self.post_tag, self.post_depth = tag, 1
                return
            if tag == self.post_tag:
                self.post_depth += 1
        if tag in {"script", "style", "blockquote"} and not self.ignored:
            self.ignored = tag
        elif tag in LINE_TAGS and not self.ignored:
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if self.finished or (self.topic and not self.post_tag):
            return
        if tag == self.ignored:
            self.ignored = ""
        if self.topic and tag == self.post_tag:
            self.post_depth -= 1
            if not self.post_depth:
                self.finished = True
        if tag in LINE_TAGS and not self.ignored:
            self.chunks.append("\n")

    def handle_data(self, data):
        if not self.finished and not self.ignored and (not self.topic or self.post_depth):
            self.chunks.append(data)


def description_studios(html, *, topic=False):
    if not isinstance(html, str) or not html:
        return None if topic else []
    parser = DescriptionText(topic)
    parser.feed(html)
    parser.close()
    if topic and not parser.post_tag:
        return None
    found = set()
    audio_lines = 0
    for raw in "".join(parser.chunks).splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        heading = AUDIO_HEADING.match(line)
        if heading and (heading.end() == len(line) or not line[heading.end()].isalnum()
                        or line[heading.end() - 1] in ":：-–— "):
            audio_lines = 24
            line = line[heading.end():]
        elif OTHER_HEADING.match(line):
            audio_lines = 0
        if audio_lines:
            found.update(find_studios(line))
            if line:
                audio_lines -= 1
    return [key for key in STUDIOS if key in found]


def find_studios(text):
    if not isinstance(text, str):
        return []
    return [key for key, pattern in PATTERNS.items() if pattern.search(text)]


def describe(release, aliases=()):
    title = release["title"]
    for alias in sorted(aliases, key=len, reverse=True):
        title = re.sub(re.escape(alias), "", title, flags=re.I)
    quality = QUALITY.search(title)
    keys = release_studios(release, title)
    return {
        **release, "dubs": keys, "dub_names": [STUDIOS[key][0] for key in keys],
        "quality": quality[0].lower() if quality else "",
    }


def release_studios(release, title=None, extra=()):
    return studio_keys(find_studios(release["title"] if title is None else title),
                       release.get("description_dubs", ()), extra)


def studio_keys(*groups):
    known = set().union(*groups)
    return [key for key in STUDIOS if key in known]
