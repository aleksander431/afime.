from .models import Anime, ListEntry, ViewingStatus
from .sequel_delivery import direct_relations


CALENDAR_STATUSES = (
    ViewingStatus.PLANNED, ViewingStatus.WATCHING, ViewingStatus.COMPLETED, ViewingStatus.REWATCHING,
)


def calendar_animes(user, *, seed_at=None):
    entries = dict(ListEntry.objects.filter(user=user).values_list("anime_id", "status"))
    identifiers = {pk for pk, status in entries.items() if status in CALENDAR_STATUSES}
    excluded = entries.keys() - identifiers
    frontier = identifiers
    sequels = {}

    while frontier:
        edges = direct_relations().filter(source_id__in=frontier).values_list("related_id", "title", "status")
        frontier = set()
        for identifier, title, status in edges:
            if identifier in identifiers or identifier in excluded:
                continue
            identifiers.add(identifier)
            frontier.add(identifier)
            sequels[identifier] = (title, status)

    if seed_at and sequels:
        saved = set(Anime.objects.filter(pk__in=sequels).values_list("pk", flat=True))
        Anime.objects.bulk_create([
            Anime(pk=pk, name=title, status=status, synced_at=seed_at)
            for pk, (title, status) in sequels.items() if pk not in saved
        ], ignore_conflicts=True)

    return Anime.objects.filter(pk__in=identifiers)
