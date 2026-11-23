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
from .models import Anime, CalendarPreference, ListEntry


TIMEZONE_COOKIE = "afime_timezone"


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


@never_cache
@login_required
@require_safe
def calendar(request):
    zone, auto_timezone = display_timezone(request)
    now = timezone.now()
    local_now = timezone.localtime(now, zone)
    today = local_now.date()
    next_week = request.GET.get("week") == "next"
    monday = today - timedelta(days=today.weekday()) + timedelta(days=7 if next_week else 0)
    days = {monday + timedelta(days=offset): [] for offset in range(7)}
    followed_ids = ListEntry.objects.filter(user=request.user).values("anime_id")
    followed = Anime.objects.filter(pk__in=followed_ids)
    problem = refresh(followed.filter(status__in=(*ACTIVE, "")), now).problem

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
            "days": days, "today": today, "week_start": monday,
            "week_end": monday + timedelta(days=6), "next_week": next_week, "pending": pending,
            "has_events": any(days.values()), "problem": problem, "latest": latest,
            "auto_timezone": auto_timezone, "calendar_timezone": str(zone),
        })
