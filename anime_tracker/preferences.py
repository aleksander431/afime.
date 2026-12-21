from . import dubs
from .models import PlaybackPreference


CHOICES = {
    "mark_percent": [(100, "В конце видео"), (95, "95%"), (90, "90%"), (85, "85%")],
    "quality": [("", "Любое"), ("720p", "720p"), ("1080p", "1080p"), ("2160p", "2160p")],
    "codec": [("", "Любой"), ("h264", "H.264 / AVC"), ("h265", "H.265 / HEVC"), ("av1", "AV1")],
    "studio": [("", "Любая"), *((key, item[0]) for key, item in dubs.STUDIOS.items())],
}


def current(user):
    return PlaybackPreference.objects.filter(user=user).first() or PlaybackPreference(user=user)


def remember_studio(user, studio):
    if studio in dubs.STUDIOS:
        PlaybackPreference.objects.update_or_create(user=user, defaults={"last_studio": studio})


def values(data):
    result = {}
    for name, choices in CHOICES.items():
        if name in data:
            options = {str(value): value for value, _ in choices}
            if str(data[name]) not in options:
                raise ValueError("Недопустимое значение настройки просмотра.")
            result[name] = options[str(data[name])]
    return result
