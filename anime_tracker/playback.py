import re
from pathlib import PurePosixPath
from time import time_ns

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import dubs, episodes, release_search, preferences
from .models import WatchHistory
from .models import EpisodeProgress, PlaybackPreference, ProgressState, ReleaseFileMapping


SEASON_EPISODE = re.compile(r"(?<!\w)(?:s(\d{1,2})[ ._-]*e|(\d{1,2})x)(\d{1,4})(?!\d)", re.I)
EPISODE = re.compile(r"(?<!\w)(?:ep(?:isode)?|серия)[ ._-]*(\d{1,4})(?!\d)", re.I)
LEADING_NUMBER = re.compile(r"^(\d{1,4})(?:v\d+)?(?=(?:[.)]\s+|\s+[-–—]\s+)\S)", re.I)
NUMBER = re.compile(r"(?:^|\s-\s)(\d{1,4})(?:v\d+)?(?=\s*(?:[\[(]|$))", re.I)
RANGE = re.compile(r"^\s*(?:[-–—&+]\s*(?:e(?:p)?\.?)?|e(?:p)?\.?|x)\s*\d", re.I)
NUMBERED_RANGE = re.compile(r"(?:^|\s-\s)\d{1,4}\s*[-–—&+]\s*\d{1,4}(?!\d)")
EXTRA = re.compile(r"(?<!\w)(?:ncop|nced|op|ed|opening|ending|trailer|preview|bonus|sample|спешл)\d*(?!\w)", re.I)
EXTRA_FOLDER = re.compile(r"extras?|specials?|bonus|samples?|ncop|nced|op|ed", re.I)
SEASON_FOLDER = re.compile(r"(?:season[ ._-]*|сезон[ ._-]*|s)(\d{1,2})", re.I)
PATH_NUMBERS = re.compile(r"([0-9]+)")
MAX_SECONDS = 7 * 24 * 60 * 60


def episode_label(filename):
    stem = PurePosixPath(filename).stem
    if EXTRA.search(stem):
        return None
    matches = list(SEASON_EPISODE.finditer(stem))
    if matches:
        if len(matches) != 1 or RANGE.match(stem[matches[0].end():]):
            return None
        first, second, number = matches[0].groups()
        return int(first or second), int(number)
    matches = (list(EPISODE.finditer(stem)) or list(LEADING_NUMBER.finditer(stem))
               or list(NUMBER.finditer(stem)))
    if len(matches) != 1 or RANGE.match(stem[matches[0].end():]):
        return None
    digits = matches[0][1]
    number = int(digits)
    if not number or (len(digits) == 4 and not digits.startswith("0")):
        return None
    return None, number


def saved_file(owner, anime_id, torrent, number):
    saved = ReleaseFileMapping.objects.filter(
        state__user=owner, state__anime_id=anime_id, number=number, info_hash=torrent["hash"],
    ).values_list("file_index", flat=True).first()
    return saved if str(saved) in torrent["files"] else None


def next_file(owner, anime, torrent, current_index, number):
    saved = saved_file(owner, anime.pk, torrent, number)
    if saved is not None:
        return saved, False
    return matching_file(torrent["files"], number, torrent["title"], episodes.total_episodes(anime), current_index)


def file_season(path, label):
    if label and label[0] is not None:
        return label[0]
    for folder in reversed(path.parts[:-1]):
        if match := SEASON_FOLDER.fullmatch(folder):
            return int(match[1])
    return None


def file_order(path):
    return tuple(int(part) if i % 2 else part for i, part in enumerate(PATH_NUMBERS.split(path.casefold())))


def is_extra(path):
    return bool(EXTRA.search(path.stem)) or any(EXTRA_FOLDER.fullmatch(folder) for folder in path.parts[:-1])


def next_in_collection(videos, current_index):
    key = str(current_index)
    if key not in videos:
        return None
    current = PurePosixPath(videos[key]["path"])
    if is_extra(current):
        return None

    siblings = {}
    for index, file in videos.items():
        path = PurePosixPath(file["path"])
        if path.parent == current.parent and not is_extra(path):
            siblings[index] = file
    label = episode_label(current.name)
    if label:
        next_index, _ = matching_file(siblings, label[1] + 1, "", None, current_index)
        return str(next_index) if next_index is not None else None

    if any(episode_label(file["name"]) for file in siblings.values()):
        return None
    ordered = sorted(siblings, key=lambda index: file_order(siblings[index]["path"]))
    next_position = ordered.index(key) + 1
    return ordered[next_position] if next_position < len(ordered) else None


def external_audio(torrent, index):
    """Assign an MKA only when the file names identify a single video in the release."""
    if not torrent.get("audio_files"):
        return []
    videos = []
    for file_id, file in torrent["files"].items():
        path = PurePosixPath(file["path"])
        label = episode_label(path.name)
        videos.append((file_id, path.stem.casefold(), label, file_season(path, label)))
    tracks = []
    for file_id, file in torrent["audio_files"].items():
        path = PurePosixPath(file["path"])
        stem = path.stem.casefold()
        label = episode_label(path.name)
        season = file_season(path, label)
        compatible = [entry for entry in videos if season is None or entry[3] in (None, season)]
        matches = [entry[0] for entry in compatible if stem == entry[1] or stem.startswith(entry[1] + ".")]
        if not matches and label and not any(EXTRA_FOLDER.fullmatch(folder) for folder in path.parts[:-1]):
            matches = [entry[0] for entry in compatible if entry[2] and entry[2][1] == label[1]]
        if matches != [str(index)]:
            continue
        studios = dubs.find_studios(str(path))
        name = " / ".join(dubs.STUDIOS[studio][0] for studio in studios) or path.stem
        tracks.append({"id": f"mka-{file_id}", "title": f"{name[:120]} (MKA)", "dubs": studios})
    return tracks


def ordered_episode(candidates, number, span):
    first, last = span
    if not 0 < first <= number <= last or len(candidates) != last - first + 1:
        return None
    if len({(path.parent, file_season(path, label)) for _, path, label in candidates}) != 1:
        return None
    ordered = sorted(candidates, key=lambda item: file_order(str(item[1])))
    if len({file_order(str(path)) for _, path, _ in ordered}) != len(ordered):
        return None
    for expected, (_, path, label) in enumerate(ordered, first):
        if label is not None and label[1] != expected:
            return None
        if label is None and (SEASON_EPISODE.search(path.stem) or EPISODE.search(path.stem)
                              or NUMBERED_RANGE.search(path.stem)):
            return None
    return ordered[number - first][0]


def matching_file(files, number, title, total, current_index=None):
    ranges = release_search.episode_ranges(title)
    if ranges and not any(first <= number <= last for first, last in ranges):
        return None, False
    seasons = release_search.known_seasons(title)
    if current_index is None and len(seasons) > 1:
        return None, True

    current_path = PurePosixPath(files.get(str(current_index), {}).get("path", ""))
    season = file_season(current_path, episode_label(current_path.name))
    candidates = []
    matches = []
    uncertain = False
    for index, file in files.items():
        path = PurePosixPath(file["path"])
        if is_extra(path):
            continue
        index = int(index)
        label = episode_label(path.name)
        candidates.append((index, path, label))
        if label is None:
            uncertain |= index != current_index
        elif label[1] == number:
            candidate_season = file_season(path, label)
            same_group = candidate_season == season and (season is not None or path.parent == current_path.parent)
            if index == current_index:
                uncertain = True
            elif current_index is None or same_group:
                matches.append(index)
            elif season is None or candidate_season is None:
                uncertain = True
    if len(matches) == 1 and not uncertain:
        return matches[0], False
    if len(matches) <= 1 and len(ranges) <= 1 and len(seasons) <= 1:
        span = next(iter(ranges), (1, total or 0))
        index = ordered_episode(candidates, number, span)
        if index is not None:
            if index != current_index:
                return index, False
            uncertain = True
    return None, uncertain or bool(matches)


def next_number(owner, anime, current, *, indexed=()):
    watched = set(EpisodeProgress.objects.filter(
        state__user=owner, state__anime=anime,
    ).filter(Q(watched=True) | Q(finished=True)).values_list("number", flat=True)) | {current}
    confirmed = episodes.confirmed_episodes(anime)
    pending = episodes.first_unwatched(watched, confirmed)
    if pending is not None:
        return pending
    if confirmed:
        return min((number for number in indexed if number not in watched), default=None)
    limit = episodes.total_episodes(anime) or episodes.MAX_EPISODE
    return next((number for number in range(current + 1, limit + 1) if number not in watched), None)


def token_salt(request):
    return f"episode-playback:{request.user.pk}:{request.session.session_key}"


def format_position(position):
    hours, seconds = divmod(position, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def open_episode(request, anime, number, torrent, index, *, indexed=()):
    with transaction.atomic():
        state = episodes.locked_state(request.user, anime.pk)
        dub = torrent.get("dub")
        if dub in dubs.STUDIOS and state.preferred_dub != dub:
            state.preferred_dub = dub
            state.save(update_fields=["preferred_dub"])
        mapping, _ = ReleaseFileMapping.objects.update_or_create(
            state=state, number=number, info_hash=torrent["hash"],
            defaults={
                "file_index": index,
                "magnet": torrent.get("link", ""),
                "release_title": torrent["title"][:255],
            },
        )
        record = state.episodes.filter(number=number).first()
        run = time_ns()
        if record is None:
            record = EpisodeProgress(state=state, number=number, watched=False)
        if not (record.watched or record.finished or record.position_seconds):
            # Keep the selected episode available even before the stream starts.
            if (record.last_file_id, record.last_file_index) != (mapping.pk, index):
                record.duration_seconds = 0
            record.last_file = mapping
            record.last_file_index = index
            record.last_played_at = timezone.now()
            record.playback_run = run
            record.playback_sequence = 0
            record.save()
        token = signing.dumps(
            [mapping.pk, state.playback_generation, run, index],
            salt=token_salt(request),
        )
    following = next_number(request.user, anime, number, indexed=indexed)
    position = record.position_seconds if record and not record.watched else 0
    same_file = record and (record.last_file_id, record.last_file_index) == (mapping.pk, index)
    prefs = preferences.current(request.user)
    return {
        "progress_token": token,
        "preferred_dub": state.preferred_dub or prefs.studio or prefs.last_studio,
        "resume_at": position if same_file else 0,
        "other_position": position if not same_file else 0,
        "position_label": format_position(position),
        "episode_watched": bool(record and record.watched),
        "has_next": following is not None,
        "following": following,
    }


def load_mapping(request, token):
    try:
        mapping_id, generation, run, index = signing.loads(
            token, salt=token_salt(request), max_age=12 * 60 * 60,
        )
    except signing.BadSignature as error:
        raise Http404 from error
    mapping = ReleaseFileMapping.objects.select_related("state__anime").filter(
        pk=mapping_id, state__user=request.user, state__playback_generation=generation,
    ).first()
    if mapping is None:
        raise Http404
    return mapping, generation, run, index


def resumable(owner):
    return EpisodeProgress.objects.filter(
        state__user=owner, watched=False, last_file__isnull=False,
    ).filter(
        Q(position_seconds__gt=0) | Q(finished=False, last_played_at__isnull=False),
    )


def detail_resume(owner, anime):
    return resumable(owner).filter(state__anime=anime).order_by(
        F("last_played_at").desc(nulls_last=True), "-pk",
    ).first()


def visible_resumable(owner):
    return resumable(owner).filter(
        Q(state__resume_hidden_through_run=0) | Q(playback_run__gt=F("state__resume_hidden_through_run")),
    )


def recent_resumable(owner):
    order = [F("last_played_at").desc(nulls_last=True), F("pk").desc()]
    return visible_resumable(owner).alias(
        season_row=Window(RowNumber(), partition_by=F("state_id"), order_by=order),
    ).filter(season_row=1).order_by(*order)


def hide_resume(owner, state_id=None):
    # An open player may still save progress after its card is removed.
    cutoff = time_ns()
    states = ProgressState.objects.filter(user=owner)
    if state_id is None:
        states = states.filter(pk__in=visible_resumable(owner).values("state_id"))
    else:
        states = states.filter(pk=state_id)
    rows = list(states.filter(resume_hidden_through_run__lt=cutoff).values_list("pk", "resume_hidden_through_run"))
    states.filter(pk__in=[pk for pk, _ in rows], resume_hidden_through_run__lt=cutoff).update(resume_hidden_through_run=cutoff)
    return cutoff, rows


@never_cache
@login_required
@require_POST
def set_dub(request):
    dub = request.POST.get("dub", "")
    if dub not in dubs.STUDIOS:
        return HttpResponseBadRequest()
    mapping, generation, _, _ = load_mapping(request, request.POST.get("token", ""))
    if ProgressState.objects.filter(
        pk=mapping.state_id, user=request.user, playback_generation=generation,
    ).update(preferred_dub=dub):
        preferences.remember_studio(request.user, dub)
    return HttpResponse(status=204)


def progress_values(data):
    values = [data.get(field, "") for field in ("position", "duration", "sequence")]
    if any(not re.fullmatch(r"[0-9]{1,9}", value) for value in values):
        return None
    position, duration, sequence = map(int, values)
    if max(position, duration) > MAX_SECONDS or (duration and position > duration) or not sequence:
        return None
    ended = data.get("ended") == "1" and duration > 0 and duration - position <= 2
    return position, duration, sequence, ended


@never_cache
@login_required
@require_POST
def save(request):
    values = progress_values(request.POST)
    if values is None:
        return HttpResponseBadRequest()
    position, duration, sequence, ended = values
    mapping, generation, run, index = load_mapping(request, request.POST.get("token", ""))
    with transaction.atomic():
        state = ProgressState.objects.select_for_update().get(pk=mapping.state_id)
        if state.playback_generation != generation or not ReleaseFileMapping.objects.filter(
            pk=mapping.pk, file_index=index,
        ).exists():
            return HttpResponse(status=409)
        record, _ = state.episodes.get_or_create(number=mapping.number, defaults={"watched": False})
        if (run, sequence) <= (record.playback_run, record.playback_sequence):
            return HttpResponse(status=204)
        prefs = preferences.current(request.user)
        threshold = prefs.mark_percent < 100 and duration and position * 100 >= prefs.mark_percent * duration
        if (ended or threshold) and not record.watched and prefs.mark_on_end:
            record.watched = True
            episodes.advance(state)
        # Count only plausible forward playback between saves, excluding seeks.
        if position or ended:
            visit, created = WatchHistory.objects.get_or_create(
                user=request.user, run=run, defaults={
                    "anime_id": state.anime_id, "number": mapping.number, "studio": state.preferred_dub,
                    "position": position, "duration": duration,
                },
            )
            if not created:
                elapsed = max(0, (timezone.now() - visit.updated_at).total_seconds())
                delta = position - visit.position
                if 0 < delta <= min(60, elapsed * 2 + 2):
                    visit.seconds += min(delta, round(elapsed))
                visit.position, visit.duration = position, duration
                visit.save()
        record.finished = record.finished or ended
        record.position_seconds = 0 if ended else position
        record.duration_seconds = duration
        record.last_played_at = timezone.now()
        record.last_file_id = mapping.pk
        record.last_file_index = index
        record.playback_run = run
        record.playback_sequence = sequence
        record.save()
    return HttpResponse(status=204)


@never_cache
@login_required
@require_POST
def preference(request):
    try:
        fields = preferences.values(request.POST)
    except ValueError:
        return HttpResponseBadRequest()
    PlaybackPreference.objects.update_or_create(
        user=request.user, defaults={"mark_on_end": request.POST.get("mark_on_end") == "1", **fields},
    )
    messages.success(request, "Настройки просмотра сохранены.")
    return redirect("account")
