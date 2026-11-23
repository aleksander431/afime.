import json
import re
from collections import defaultdict

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import dubs, episodes, playback, schedule
from .models import (
    Anime, AnimeRating, Bookmark, CalendarPreference, EpisodeProgress, ListEntry,
    NotificationPreference, PlaybackPreference, ProgressState, ReleaseFileMapping,
    SequelSubscription, ViewingStatus,
)
from .shikimori import positive_id


VERSION = 2
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_TITLES = 10_000
MAX_EPISODE_RECORDS = 100_000
MAX_FILE_INDEX = 2**31 - 1
INFO_HASH = re.compile(r"[0-9a-f]{40}", re.I | re.ASCII)
COLLECTIONS = (
    ("status", ListEntry, "status"),
    ("rating", AnimeRating, "value"),
    ("bookmark", Bookmark, None),
    ("subscribed", SequelSubscription, None),
)
PREFERENCES = (
    (CalendarPreference, {"timezone": ""}),
    (PlaybackPreference, {"mark_on_end": True}),
    (NotificationPreference, {"new_episodes": True, "sequels": True}),
)


def preferences(owner):
    result = {}
    for model, defaults in PREFERENCES:
        saved = model.objects.filter(user=owner).values(*defaults).first()
        if saved is not None:
            result.update(saved)
    return result


def export(owner):
    entries = defaultdict(dict)
    for key, model, field in COLLECTIONS:
        rows = model.objects.filter(user=owner)
        if field:
            for identifier, value in rows.values_list("anime_id", field):
                entries[identifier][key] = value
        else:
            for identifier in rows.values_list("anime_id", flat=True):
                entries[identifier][key] = True

    for identifier, dub in ProgressState.objects.filter(user=owner).exclude(preferred_dub="").values_list(
        "anime_id", "preferred_dub",
    ):
        entries[identifier]["preferred_dub"] = dub
    records = EpisodeProgress.objects.filter(state__user=owner).select_related("state", "last_file").order_by("number")
    for record in records.iterator():
        item = {"number": record.number, "watched": record.watched}
        for field in ("finished", "position_seconds", "duration_seconds"):
            if value := getattr(record, field):
                item[field] = value
        if record.last_played_at:
            item["last_played_at"] = record.last_played_at.isoformat()
        mapping = record.last_file
        if (mapping and mapping.state_id == record.state_id and mapping.number == record.number
                and INFO_HASH.fullmatch(mapping.info_hash) and record.last_file_index is not None):
            item["file"] = {
                "info_hash": mapping.info_hash, "file_index": record.last_file_index, "release_title": mapping.release_title,
            }
        entries[record.state.anime_id].setdefault("episodes", []).append(item)

    anime = Anime.objects.in_bulk(entries)
    return {
        "version": VERSION,
        "anime": [{"id": identifier, "title": anime[identifier].title, **entries[identifier]}
                  for identifier in sorted(entries.keys() & anime.keys())],
        "settings": preferences(owner),
    }


def checked(value, valid, field):
    if not valid:
        raise ValueError(f"Некорректное поле «{field}».")
    return value


def bounded(value, low, high, field):
    return checked(value, type(value) is int and low <= value <= high, field)


def string(value, limit, field):
    checked(value, isinstance(value, str) and len(value) <= limit and "\x00" not in value, field)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"Некорректное поле «{field}».") from error
    return value


def flag(value, field):
    return checked(value, type(value) is bool, field)


def clean_episode(item):
    checked(item, isinstance(item, dict), "episodes")
    number = bounded(item.get("number"), 1, episodes.MAX_EPISODE, "number")
    position = bounded(item.get("position_seconds", 0), 0, playback.MAX_SECONDS, "position_seconds")
    duration = bounded(item.get("duration_seconds", 0), 0, playback.MAX_SECONDS, "duration_seconds")
    checked(position, not duration or position <= duration, "position_seconds")
    result = {"number": number, "watched": flag(item.get("watched", True), "watched")}
    if flag(item.get("finished", False), "finished"):
        result["finished"] = True
    if position:
        result["position_seconds"] = position
    if duration:
        result["duration_seconds"] = duration
    if (played := item.get("last_played_at")) is not None:
        try:
            parsed = parse_datetime(string(played, 40, "last_played_at"))
            timestamp = parsed.timestamp() if parsed and timezone.is_aware(parsed) else None
        except (ValueError, OverflowError, OSError):
            timestamp = None
        checked(played, timestamp is not None, "last_played_at")
        result["last_played_at"] = parsed.isoformat()
    if "file" in item:
        file = item["file"]
        checked(file, isinstance(file, dict), "file")
        info_hash = string(file.get("info_hash"), 40, "info_hash")
        checked(info_hash, INFO_HASH.fullmatch(info_hash), "info_hash")
        result["file"] = {
            "info_hash": info_hash.lower(),
            "file_index": bounded(file.get("file_index"), 0, MAX_FILE_INDEX, "file_index"),
            "release_title": string(file.get("release_title", ""), 255, "release_title"),
        }
    return result


def clean_anime(item, version, episodes_left):
    checked(item, isinstance(item, dict), "anime")
    identifier = positive_id(item.get("id"))
    title = string(item.get("title"), 255, "title").strip()
    checked(identifier, identifier is not None, "id")
    checked(title, bool(title), "title")
    entry = {"id": identifier, "title": title}
    if "status" in item:
        status = item["status"]
        entry["status"] = checked(status, status in ViewingStatus.values, "status")
    if "rating" in item:
        entry["rating"] = bounded(item["rating"], 1, 10, "rating")
    dub = string(item.get("preferred_dub", ""), 32, "preferred_dub")
    if dub:
        entry["preferred_dub"] = checked(dub, dub in dubs.STUDIOS, "preferred_dub")
    for key in ("bookmark", "subscribed"):
        if flag(item.get(key, False), key):
            entry[key] = True

    records = item.get("episodes", [])
    checked(records, isinstance(records, list) and len(records) <= episodes_left, "episodes")
    if version == 1 and "watched_count" in item and "episodes" not in item:
        count = bounded(item["watched_count"], 0, min(episodes.MAX_EPISODE, episodes_left), "watched_count")
        records = [{"number": number, "watched": True} for number in range(1, count + 1)]
    if records:
        cleaned = [clean_episode(record) for record in records]
        checked(cleaned, len({record["number"] for record in cleaned}) == len(cleaned), "episodes")
        entry["episodes"] = cleaned
    return entry


def decode(upload):
    if upload.size > MAX_UPLOAD_BYTES:
        raise ValueError("Выберите JSON-файл размером до 16 МБ.")
    try:
        data = json.loads(upload.read().decode("utf-8-sig"))
    except (ValueError, RecursionError) as error:
        raise ValueError("Не удалось прочитать JSON-файл afime.") from error
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in (1, VERSION):
        raise ValueError("Эта версия файла afime не поддерживается.")
    items = data.get("anime")
    checked(items, isinstance(items, list) and len(items) <= MAX_TITLES, "anime")
    entries = {}
    episodes_left = MAX_EPISODE_RECORDS
    for item in items:
        entry = clean_anime(item, data["version"], episodes_left)
        identifier = entry["id"]
        if identifier in entries:
            raise ValueError("В файле один тайтл указан несколько раз.")
        episodes_left -= len(entry.get("episodes", ()))
        entries[identifier] = entry

    raw_settings = data.get("settings", {})
    checked(raw_settings, isinstance(raw_settings, dict), "settings")
    settings = {}
    if "timezone" in raw_settings:
        zone = string(raw_settings["timezone"], 64, "timezone")
        settings["timezone"] = checked(zone, not zone or schedule.zone_info(zone) is not None, "timezone")
    for key in ("mark_on_end", "new_episodes", "sequels"):
        if key in raw_settings:
            settings[key] = flag(raw_settings[key], key)
    return {"anime": [entries[key] for key in sorted(entries)], "settings": settings}


def preview(owner, data):
    entries = {entry["id"]: entry for entry in data["anime"]}
    identifiers = list(entries)
    known = Anime.objects.in_bulk(identifiers)
    counts = [("Карточки аниме", len(identifiers) - len(known))]
    for (key, model, _), label in zip(COLLECTIONS, ("Статусы", "Оценки", "Закладки", "Подписки на продолжения")):
        incoming = {identifier for identifier, entry in entries.items() if key in entry}
        saved = model.objects.filter(user=owner, anime_id__in=incoming).values_list("anime_id", flat=True)
        counts.append((label, len(incoming.difference(saved))))
    saved_episodes = set(EpisodeProgress.objects.filter(
        state__user=owner, state__anime_id__in=identifiers,
    ).values_list("state__anime_id", "number"))
    counts.append(("Отметки и позиции серий", sum(
        (identifier, record["number"]) not in saved_episodes
        for identifier, entry in entries.items() for record in entry.get("episodes", ())
    )))
    selected = set(ProgressState.objects.filter(user=owner, anime_id__in=identifiers).exclude(
        preferred_dub="",
    ).values_list("anime_id", flat=True))
    counts.append(("Предпочтения озвучки", sum(
        "preferred_dub" in entry and identifier not in selected for identifier, entry in entries.items()
    )))
    counts.append(("Настройки аккаунта", len(data["settings"].keys() - preferences(owner).keys())))
    return {
        "counts": counts, "has_changes": any(count for _, count in counts),
        "titles": [known[identifier].title if identifier in known else entries[identifier]["title"]
                   for identifier in identifiers[:20]],
        "other_titles": max(0, len(identifiers) - 20),
    }


def restore_progress(owner, entries):
    progress = {entry["id"]: entry for entry in entries if "episodes" in entry or "preferred_dub" in entry}
    states = ProgressState.objects.filter(user=owner, anime_id__in=progress)
    existing = set(states.values_list("anime_id", flat=True))
    ProgressState.objects.bulk_create([
        ProgressState(user=owner, anime_id=identifier) for identifier in progress if identifier not in existing
    ], ignore_conflicts=True)
    locked = list(states.order_by("anime_id").select_for_update())
    saved_numbers = defaultdict(set)
    for state_id, number in EpisodeProgress.objects.filter(state__in=locked).values_list("state_id", "number"):
        saved_numbers[state_id].add(number)
    restored = []
    changed = []
    for state in locked:
        entry = progress[state.anime_id]
        new_records = [record for record in entry.get("episodes", ()) if record["number"] not in saved_numbers[state.pk]]
        for record in new_records:
            fields = {key: value for key, value in record.items() if key not in ("file", "last_played_at")}
            if "last_played_at" in record:
                fields["last_played_at"] = parse_datetime(record["last_played_at"])
            if file := record.get("file"):
                mapping, _ = ReleaseFileMapping.objects.get_or_create(
                    state=state, number=record["number"], info_hash=file["info_hash"],
                    defaults={
                        "file_index": file["file_index"], "release_title": file["release_title"],
                        "magnet": f"magnet:?xt=urn:btih:{file['info_hash']}",
                    },
                )
                fields.update(last_file=mapping, last_file_index=file["file_index"])
            restored.append(EpisodeProgress(state=state, **fields))
        dub = entry.get("preferred_dub", "")
        if new_records or (dub and not state.preferred_dub):
            state.version += bool(new_records)
            state.preferred_dub = state.preferred_dub or dub
            changed.append(state)
    EpisodeProgress.objects.bulk_create(restored)
    ProgressState.objects.bulk_update(changed, ["version", "preferred_dub"])


@transaction.atomic
def restore(owner, data):
    entries = data["anime"]
    known = set(Anime.objects.filter(pk__in=[entry["id"] for entry in entries]).values_list("pk", flat=True))
    now = timezone.now()
    Anime.objects.bulk_create([
        Anime(pk=entry["id"], name=entry["title"], synced_at=now) for entry in entries if entry["id"] not in known
    ], ignore_conflicts=True)
    for key, model, field in COLLECTIONS:
        model.objects.bulk_create([
            model(user=owner, anime_id=entry["id"], **({field: entry[key]} if field else {}))
            for entry in entries if key in entry
        ], ignore_conflicts=True)
    for model, defaults in PREFERENCES:
        fields = {key: data["settings"][key] for key in defaults if key in data["settings"]}
        if fields:
            model.objects.get_or_create(user=owner, defaults=fields)
    restore_progress(owner, entries)
