from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from django import forms
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .release_sync import ACTIVE, refresh
from . import sequel_sync
from .calendar_titles import calendar_animes
from .models import Anime, CalendarPreference


TIMEZONE_COOKIE = "afime_timezone"
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def zone_info(name):
    if not name or len(name) > 64:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def saved_timezone(user):
    return CalendarPreference.objects.filter(user=user).values_list("timezone", flat=True).first() or ""


def display_timezone(request):
    preferred = zone_info(saved_timezone(request.user))
    browser = zone_info(request.COOKIES.get(TIMEZONE_COOKIE, ""))
    return preferred or browser or timezone.get_default_timezone(), preferred is None


@lru_cache(maxsize=1)
def timezone_choices():
    return tuple(sorted(available_timezones()))


class CalendarTimezoneForm(forms.Form):
    zone = forms.CharField(
        label="Часовой пояс", max_length=64, required=False,
        help_text="Если поле пустое, используется часовой пояс браузера.",
        widget=forms.TextInput(attrs={
            "list": "calendar-zones", "placeholder": "По часовому поясу браузера",
            "autocomplete": "off", "spellcheck": "false",
        }),
    )

    def clean_zone(self):
        name = self.cleaned_data["zone"]
        if name and name not in timezone_choices():
            raise forms.ValidationError("Выбери часовой пояс из списка.")
        return name


@dataclass(frozen=True)
class Event:
    anime: Anime
    label: str
    day: date | None = None
    at: datetime | None = None
    partial_date: str = ""
    awaiting_confirmation: bool = False
    episode_number: int | None = None


def event_for(anime, local_now):
    if anime.status == Anime.Status.ANONS:
        if len(anime.aired_on) == 10:
            try:
                day = date.fromisoformat(anime.aired_on)
            except ValueError:
                return Event(anime, "Премьера")
            else:
                return Event(anime, "Премьера", day=day, awaiting_confirmation=day < local_now.date())
        return Event(anime, "Премьера", partial_date=anime.aired_on)
    if anime.status != Anime.Status.ONGOING:
        return None
    if anime.episodes and anime.episodes_aired is not None and anime.episodes_aired >= anime.episodes:
        return None
    number = anime.episodes_aired + 1 if anime.episodes_aired is not None else None
    label = f"Ожидаемая серия {number}" if number else "Ожидаемая серия"
    if anime.next_episode_at is None:
        return Event(anime, label, episode_number=number)
    starts = timezone.localtime(anime.next_episode_at, local_now.tzinfo)
    return Event(
        anime, label, starts.date(), starts,
        awaiting_confirmation=anime.next_episode_at <= local_now, episode_number=number,
    )


def shift_month(month, offset):
    year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, index + 1, 1) if date.min.year <= year <= date.max.year else None


def calendar_month(params, today):
    if value := params.get("month"):
        if len(value) == 7:
            try:
                return date.fromisoformat(f"{value}-01")
            except ValueError:
                pass
    elif params.get("week") == "next":
        today += timedelta(days=7 - today.weekday())
    return today.replace(day=1)


def refresh_calendar(user, now):
    followed = calendar_animes(user, seed_at=now)
    schedule = refresh(followed.filter(status__in=(*ACTIVE, "")), now)
    if schedule.retry_at:
        return followed, schedule.problem

    relationships = sequel_sync.refresh(now, animes=followed, batches=1)
    if not relationships.checked and not relationships.problem:
        return followed, schedule.problem

    expanded = calendar_animes(user, seed_at=now)
    new_seasons = expanded.exclude(pk__in=followed).filter(status__in=(*ACTIVE, ""))
    new_schedule = refresh(new_seasons, now)
    return expanded, schedule.problem or new_schedule.problem or relationships.problem


@never_cache
@login_required
@require_safe
def calendar(request):
    zone, auto_timezone = display_timezone(request)
    now = timezone.now()
    local_now = timezone.localtime(now, zone)
    today = local_now.date()
    month = calendar_month(request.GET, today)
    first_weekday, length = monthrange(month.year, month.month)
    days = {month.replace(day=number): [] for number in range(1, length + 1)}
    followed, problem = refresh_calendar(request.user, now)

    pending = []
    latest = None
    for anime in followed.filter(status__in=ACTIVE).order_by("pk"):
        if anime.schedule_synced_at and (latest is None or anime.schedule_synced_at > latest):
            latest = anime.schedule_synced_at
        event = event_for(anime, local_now)
        if event is None:
            continue
        if event.day in days:
            days[event.day].append(event)
        elif event.day is None:
            pending.append(event)
        elif event.day < today:
            pending.append(Event(anime, event.label, awaiting_confirmation=True))
    for events in days.values():
        events.sort(key=lambda event: (
            event.at is None, event.at.timestamp() if event.at else 0, event.anime.title.casefold(),
        ))
    pending.sort(key=lambda event: (not event.partial_date, event.partial_date, event.anime.title.casefold()))
    with timezone.override(zone):
        return render(request, "schedule/calendar.html", {
            "days": days, "today": today, "month": month, "weekdays": WEEKDAYS,
            "leading_days": range(first_weekday), "trailing_days": range(-(first_weekday + length) % 7),
            "previous_month": shift_month(month, -1), "next_month": shift_month(month, 1),
            "current_month": month == today.replace(day=1), "pending": pending,
            "has_events": any(days.values()), "problem": problem, "latest": latest,
            "auto_timezone": auto_timezone, "calendar_timezone": str(zone),
        })
