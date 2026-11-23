import re
from dataclasses import dataclass
from unicodedata import normalize


SEASON_MARKER = re.compile(
    r"(?<![\w])(?:season|сезон|тв|tv)[ ._–-]*(\d{1,2})(?!\d)"
    r"|(?<!\d)(\d{1,2})(?:st|nd|rd|th)[ ._-]+season\b"
    r"|第\s*(\d{1,2})\s*期"
    r"|(?<![\w])s(\d{1,2})(?=e\d|\b)"
    r"|(?<!\w)(\d{1,2})x(?=\d)", re.I,
)
SEASON_SUFFIX = re.compile(
    r"(?:\s+|[\[(])(?:(?:season|сезон|тв)[ ._–-]*\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season"
    r"|s\d{1,2})\s*[)\]]?\s*$|\s*第\s*\d{1,2}\s*期\s*$", re.I,
)
EPISODE_MARKER = re.compile(
    r"(?<!\w)(?:s\d{1,2}e|\d{1,2}x|сер(?:ия|ии|ий)\s+|episodes?\s+|эпизод(?:ы|ов)?\s+)"
    r"(\d{1,4})(?:\s*[-–—]\s*(?:e)?(\d{1,4}))?(?!\d)", re.I,
)
EPISODE_BATCH = re.compile(r"\[\s*(\d{1,4})\s+(?:из|of)\s+(\d{1,4})\s*\]", re.I)
EPISODE_SPAN = re.compile(r"\[\s*(\d{1,4})\s*[-–—]\s*(\d{1,4})(?:\s+(?:из|of)\s+\d{1,4})?\s*\]", re.I)
WORDS = re.compile(r"[^\W_]+")
JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
CYRILLIC = re.compile(r"[а-яё]", re.I)
PREFERRED_TRACKERS = (
    {"rutracker", "rutrackerorg", "rutrackernet"},
    {"rutor", "rutorinfo", "rutororg", "newrutor", "newrutorinfo", "newrutororg"},
    {"aniliberty", "anilibertytv", "anilibertyorg", "anilibria", "anilibriaorg", "anilibriahelp", "anilibriatv"},
    {"anistar", "anistartv", "anidub", "anidubcom", "anibelka", "anibelkatv", "animevost", "animevostorg",
     "animelayer", "animelayerru", "animaunt", "animauntorg", "nnmclub", "nnmclubto", "kinozal", "kinozaltv",
     "megapeer", "megapeervip", "korsars", "korsarsnet"},
)


def tracker_priority(indexer):
    key = re.sub(r"[^a-z0-9]", "", normalize("NFKC", indexer or "").casefold())
    key = key.removeprefix("www")
    return next((i for i, names in enumerate(PREFERRED_TRACKERS) if key in names), len(PREFERRED_TRACKERS))


def normalized_title(value):
    return " ".join(WORDS.findall(normalize("NFKC", value).casefold().replace("ё", "е")))


def known_seasons(title):
    return {int(next(value for value in match.groups() if value)) for match in SEASON_MARKER.finditer(title)}


def base_title(title, season):
    cleaned = title.strip(" -–—:.,")
    base = SEASON_SUFFIX.sub("", cleaned).strip(" -–—:.,")
    if season is not None and base == cleaned:
        base = re.sub(rf"\s+{season}$", "", cleaned).strip(" -–—:.,")
    return base


@dataclass(frozen=True)
class CatalogSearch:
    queries: tuple[str, ...]
    season: int | None
    numbered_titles: tuple[str, ...]

    @classmethod
    def from_titles(cls, titles):
        titles = tuple(titles)
        seasons = set().union(*(known_seasons(title) for title in titles))
        season = next(iter(seasons)) if len(seasons) == 1 else None
        variants = [(title, base_title(title, season)) for title in titles]
        queries = {titles[0].casefold(): titles[0]} if titles else {}
        for title, base in variants:
            if base and base != title and CYRILLIC.search(base):
                queries.setdefault(base.casefold(), base)
        numbered = []
        for title, base in variants:
            if season is not None and base != title:
                numbered.append(normalized_title(title))
            for variant in (title, base):
                if variant:
                    queries.setdefault(variant.casefold(), variant)
        return cls(tuple(queries.values()), season, tuple(numbered))

    def matches(self, title):
        haystack = normalized_title(title)
        for query in self.queries:
            needle = normalized_title(query)
            if needle and (f" {needle} " in f" {haystack} " or (JAPANESE.search(needle) and needle in haystack)):
                return True
        return False

    def season_rank(self, title):
        if self.season is None:
            return 0
        seasons = known_seasons(title)
        if self.season in seasons:
            return 0
        if seasons:
            return 2
        haystack = f" {normalized_title(title)} "
        return 0 if any(f" {alias} " in haystack for alias in self.numbered_titles) else 1


def episode_rank(title, episode):
    if episode is None:
        return 0
    ranges = episode_ranges(title)
    if not ranges:
        return 1
    return 0 if any(first <= episode <= last for first, last in ranges) else 2


def episode_ranges(title):
    marked = {(int(match[1]), int(match[2] or match[1])) for match in EPISODE_MARKER.finditer(title)}
    if marked:
        return marked
    intervals = {(int(match[1]), int(match[2])) for match in EPISODE_SPAN.finditer(title)}
    return intervals or {(1, int(match[1])) for match in EPISODE_BATCH.finditer(title) if 0 < int(match[1]) <= int(match[2])}
