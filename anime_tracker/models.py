from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.utils import timezone


def link_expiry():
    return timezone.now() + timedelta(hours=24)


class AccountLink(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        limit_choices_to={"is_active": True},
        verbose_name="Пользователь для сброса пароля",
        help_text="Оставьте поле пустым, чтобы создать приглашение для нового пользователя.",
    )
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создана")
    expires_at = models.DateTimeField(default=link_expiry, verbose_name="Действует до")
    used_at = models.DateTimeField(null=True, blank=True, verbose_name="Использована")

    class Meta:
        verbose_name = "одноразовая ссылка"
        verbose_name_plural = "одноразовые ссылки"

    def __str__(self):
        if self.user_id:
            return f"Сброс пароля для {self.user}"
        return f"Приглашение №{self.pk}"


class AccountAccess(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    session_version = models.PositiveIntegerField(default=1)


class LoginWindow(models.Model):
    client = models.CharField(max_length=64, primary_key=True)
    started_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)


class Anime(models.Model):
    class Status(models.TextChoices):
        ANONS = "anons", "Анонс"
        ONGOING = "ongoing", "Онгоинг"
        RELEASED = "released", "Завершено"

    class Kind(models.TextChoices):
        TV = "tv", "Сериал"
        MOVIE = "movie", "Фильм"
        OVA = "ova", "OVA"
        ONA = "ona", "ONA"
        SPECIAL = "special", "Спецвыпуск"
        TV_SPECIAL = "tv_special", "Телеспецвыпуск"
        MUSIC = "music", "Клип"
        PV = "pv", "Проморолик"
        CM = "cm", "Реклама"

    shikimori_id = models.PositiveBigIntegerField(primary_key=True)
    name = models.CharField(max_length=255, blank=True)
    russian = models.CharField(max_length=255, blank=True)
    english = models.CharField(max_length=255, blank=True)
    japanese = models.CharField(max_length=255, blank=True)
    source_url = models.URLField(max_length=500, blank=True)
    poster_url = models.URLField(max_length=500, blank=True)
    kind = models.CharField(max_length=32, choices=Kind, blank=True)
    status = models.CharField(max_length=32, choices=Status, blank=True, db_index=True)
    season = models.CharField(max_length=32, blank=True)
    score = models.DecimalField(max_digits=4, decimal_places=2, null=True)
    popularity = models.PositiveBigIntegerField(default=0)
    episodes = models.PositiveIntegerField(null=True)
    episodes_aired = models.PositiveIntegerField(null=True)
    aired_on = models.CharField(max_length=10, blank=True)
    released_on = models.CharField(max_length=10, blank=True)
    next_episode_at = models.DateTimeField(null=True, db_index=True)
    schedule_synced_at = models.DateTimeField(null=True)
    schedule_attempted_at = models.DateTimeField(null=True)
    sequels_synced_at = models.DateTimeField(null=True)
    sequels_attempted_at = models.DateTimeField(null=True)
    description = models.TextField(blank=True)
    banner_url = models.URLField(max_length=500, blank=True)
    duration = models.PositiveIntegerField(null=True)
    studios = models.JSONField(default=list)
    genres = models.JSONField(default=list)
    synonyms = models.JSONField(default=list)
    synced_at = models.DateTimeField()
    details_synced_at = models.DateTimeField(null=True)

    @property
    def title(self):
        return self.russian or self.name or self.english or f"Аниме №{self.pk}"

    @property
    def other_titles(self):
        return tuple(dict.fromkeys(
            title for title in (self.name, self.english, self.japanese, *self.synonyms)
            if title and title != self.title
        ))

    @property
    def status_label(self):
        return self.get_status_display() if self.status in self.Status.values else "Статус уточняется"

    @property
    def kind_label(self):
        return self.get_kind_display() if self.kind in self.Kind.values else "Формат уточняется"


class AnimeRelation(models.Model):
    source = models.ForeignKey(Anime, on_delete=models.CASCADE, related_name="relations")
    related_id = models.PositiveBigIntegerField()
    title = models.CharField(max_length=255)
    kind = models.CharField(max_length=40)
    label = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=32, choices=Anime.Status, blank=True)

    @property
    def sequel_stage_label(self):
        stage = SEQUEL_STAGES.get(self.status)
        return stage.label if stage else "Статус уточняется"

    class Meta:
        ordering = ("id",)
        constraints = [
            models.UniqueConstraint(fields=("source", "related_id", "kind"), name="unique_anime_relation"),
        ]


class CatalogGenre(models.Model):
    shikimori_id = models.PositiveBigIntegerField(primary_key=True)
    name = models.CharField(max_length=80)
    synced_at = models.DateTimeField()


class CatalogPage(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    anime_ids = models.JSONField(default=list)
    has_next = models.BooleanField(default=False)
    fetched_at = models.DateTimeField()


class ViewingStatus(models.TextChoices):
    PLANNED = "planned", "Запланировано"
    WATCHING = "watching", "Смотрю"
    COMPLETED = "completed", "Просмотрено"
    ON_HOLD = "on_hold", "На паузе"
    DROPPED = "dropped", "Брошено"
    REWATCHING = "rewatching", "Пересматриваю"


class ListEntry(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    status = models.CharField(max_length=16, choices=ViewingStatus)
    version = models.PositiveBigIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    episode_watermark = models.PositiveIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "anime"), name="unique_anime_list_entry"),
            models.CheckConstraint(condition=models.Q(status__in=ViewingStatus.values), name="valid_viewing_status"),
        ]


class Bookmark(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "anime"), name="unique_anime_bookmark")]


class AnimeRating(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    value = models.PositiveSmallIntegerField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "anime"), name="unique_anime_rating"),
            models.CheckConstraint(condition=models.Q(value__range=(1, 10)), name="valid_anime_rating"),
        ]


class ProgressState(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    version = models.PositiveBigIntegerField(default=0)
    playback_generation = models.PositiveBigIntegerField(default=0)
    preferred_dub = models.CharField(max_length=32, blank=True)
    resume_hidden_through_run = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "anime"), name="unique_progress_state")]


class ReleaseFileMapping(models.Model):
    state = models.ForeignKey(ProgressState, on_delete=models.CASCADE)
    number = models.PositiveSmallIntegerField()
    info_hash = models.CharField(max_length=40)
    file_index = models.PositiveIntegerField()
    magnet = models.TextField(blank=True)
    release_title = models.CharField(max_length=255, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("state", "number", "info_hash"), name="unique_release_file_mapping"),
            models.CheckConstraint(condition=models.Q(number__range=(1, 10000)), name="valid_mapping_episode"),
        ]


class EpisodeProgress(models.Model):
    state = models.ForeignKey(ProgressState, on_delete=models.CASCADE, related_name="episodes")
    number = models.PositiveSmallIntegerField()
    watched = models.BooleanField(default=True)
    finished = models.BooleanField(default=False)
    position_seconds = models.PositiveIntegerField(default=0)
    duration_seconds = models.PositiveIntegerField(default=0)
    last_played_at = models.DateTimeField(null=True)
    last_file = models.ForeignKey(ReleaseFileMapping, on_delete=models.SET_NULL, null=True)
    last_file_index = models.PositiveIntegerField(null=True)
    playback_run = models.PositiveBigIntegerField(default=0)
    playback_sequence = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("state", "number"), name="unique_episode_progress"),
            models.CheckConstraint(condition=models.Q(number__range=(1, 10000)), name="valid_episode_number"),
        ]


class PlaybackPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    mark_on_end = models.BooleanField(default=True)
    mark_percent = models.PositiveSmallIntegerField(default=100)
    quality = models.CharField(max_length=5, blank=True)
    codec = models.CharField(max_length=8, blank=True)
    studio = models.CharField(max_length=32, blank=True)
    last_studio = models.CharField(max_length=32, blank=True)


class PlayerContext(models.Model):
    key = models.CharField(primary_key=True, max_length=32)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    session_digest = models.CharField(max_length=64)
    expires = models.DateTimeField(db_index=True)
    data = models.JSONField(default=dict)


class WatchHistory(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    number = models.PositiveSmallIntegerField()
    run = models.PositiveBigIntegerField()
    position = models.PositiveIntegerField()
    duration = models.PositiveIntegerField()
    seconds = models.PositiveIntegerField(default=0)
    studio = models.CharField(max_length=32, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "run"], name="history_user_run")]
        indexes = [models.Index(fields=["user", "-updated_at"])]


class CalendarPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    timezone = models.CharField(max_length=64)


class NotificationPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    new_episodes = models.BooleanField(default=True)
    sequels = models.BooleanField(default=True)


class SequelStage(models.IntegerChoices):
    ANNOUNCED = 1, "Продолжение анонсировано"
    AIRING = 2, "Продолжение начало выходить"
    RELEASED = 3, "Продолжение вышло полностью"


SEQUEL_STAGES = {
    Anime.Status.ANONS: SequelStage.ANNOUNCED,
    Anime.Status.ONGOING: SequelStage.AIRING,
    Anime.Status.RELEASED: SequelStage.RELEASED,
}


class SequelSubscription(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    created_at = models.DateTimeField(default=timezone.now)
    baseline_ready = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("user", "anime"), name="unique_sequel_subscription")]


class SequelProgress(models.Model):
    subscription = models.ForeignKey(SequelSubscription, on_delete=models.CASCADE, related_name="stages")
    sequel_id = models.PositiveBigIntegerField()
    stage = models.PositiveSmallIntegerField(choices=SequelStage)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("subscription", "sequel_id"), name="unique_sequel_stage"),
            models.CheckConstraint(condition=models.Q(stage__in=SequelStage.values), name="valid_sequel_stage"),
        ]


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    anime = models.ForeignKey(Anime, on_delete=models.CASCADE)
    first_episode = models.PositiveIntegerField(null=True)
    last_episode = models.PositiveIntegerField(null=True)
    stage = models.PositiveSmallIntegerField(choices=SequelStage, null=True)
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "anime_tracker_episodenotification"
        ordering = ("-created_at", "-pk")
        indexes = [models.Index(fields=("user", "read_at"), name="episode_notice_inbox")]
        constraints = [
            models.UniqueConstraint(fields=("user", "anime", "last_episode"), name="unique_episode_notice"),
            models.UniqueConstraint(fields=("user", "anime", "stage"), name="unique_sequel_notice"),
            models.CheckConstraint(
                condition=models.Q(
                    stage__isnull=True, first_episode__isnull=False, last_episode__isnull=False,
                    first_episode__gte=1, last_episode__gte=models.F("first_episode"),
                ) | models.Q(
                    stage__isnull=False, stage__in=SequelStage.values,
                    first_episode__isnull=True, last_episode__isnull=True,
                ),
                name="valid_notice_event",
            ),
        ]

    @property
    def message(self):
        if self.stage is not None:
            return self.get_stage_display()
        if self.first_episode == self.last_episode:
            return f"Вышла серия {self.first_episode}"
        return f"Вышли серии {self.first_episode}–{self.last_episode}"


class MagnetPlayback(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    info_hash = models.CharField(max_length=40)
    file_index = models.PositiveIntegerField()
    file_name = models.TextField()
    position_seconds = models.PositiveIntegerField(default=0)
    playback_run = models.PositiveBigIntegerField(default=0)
    playback_sequence = models.PositiveBigIntegerField(default=0)


class WatchRoom(models.Model):
    info_hash = models.CharField(max_length=40, blank=True)
    file_index = models.PositiveIntegerField(default=0)
    file_name = models.TextField(blank=True)
    content_type = models.CharField(max_length=32, blank=True)
    external_audio = models.JSONField(default=list, blank=True)
    media_revision = models.PositiveBigIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=0)
    position = models.FloatField(default=0)
    paused = models.BooleanField(default=True)
    auto_next = models.BooleanField(default=False)
    cancelled_next_media = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)


class WatchRoomPresence(models.Model):
    class Status(models.TextChoices):
        WATCHING = "watching", "Смотрит"
        PAUSED = "paused", "На паузе"
        LOADING = "loading", "Загрузка"
        RECONNECTING = "reconnecting", "Переподключается"
        ERROR = "error", "Ошибка видео"
        PRESENT = "present", "В комнате"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    visit = models.UUIDField()
    last_seen = models.DateTimeField(db_index=True)
    has_left = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PRESENT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "visit"], name="unique_watch_room_visit")]


class SyncState(models.Model):
    name = models.CharField(max_length=40, primary_key=True)
    last_success_at = models.DateTimeField(null=True)
    next_attempt_at = models.DateTimeField(null=True)
    failures = models.PositiveIntegerField(default=0)
    problem = models.CharField(max_length=255, blank=True)


class IntegrationCheck(models.Model):
    class Service(models.TextChoices):
        SHIKIMORI = "shikimori", "Shikimori"
        JACRED = "jacred", "JacRed"
        TORRSERVER = "torrserver", "TorrServer"

    class Status(models.TextChoices):
        CONNECTED = "connected", "Подключено"
        NOT_CONFIGURED = "not_configured", "Не настроено"
        UNAVAILABLE = "unavailable", "Недоступно"
        UNCHECKED = "unchecked", "Ещё не проверено"

    service = models.CharField(max_length=16, primary_key=True, choices=Service)
    status = models.CharField(max_length=16, choices=Status, default=Status.UNCHECKED)
    configuration = models.CharField(max_length=64, blank=True)
    checked_at = models.DateTimeField(null=True)
    last_success_at = models.DateTimeField(null=True)
    detail = models.CharField(max_length=255, blank=True)
    indexer_count = models.PositiveIntegerField(null=True)
    indexed_tracker_count = models.PositiveIntegerField(null=True)
    tracker_counts = models.JSONField(default=dict, blank=True)
    history = models.JSONField(default=list, blank=True)


class RoomInvitation(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    room = models.ForeignKey(WatchRoom, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)


class CastStream(models.Model):
    in_room = models.BooleanField(default=False)
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)
    info_hash = models.CharField(max_length=64)
    file_index = models.PositiveIntegerField()
    file_name = models.TextField()
    content_type = models.CharField(max_length=128)
    audio = models.CharField(max_length=16, blank=True)
    external_audio = models.JSONField(default=list)


class ServerSample(models.Model):
    at = models.DateTimeField(primary_key=True, default=timezone.now)
    cpu = models.FloatField(null=True)
    ram = models.FloatField(null=True)
    gpu = models.PositiveSmallIntegerField(null=True)
    viewers = models.PositiveIntegerField()
    issues = models.JSONField(default=dict)


class CastReport(models.Model):
    # One-way correlation key. Never store a playable URL in diagnostics.
    key = models.CharField(primary_key=True, max_length=64)
    at = models.DateTimeField(default=timezone.now, db_index=True)
    audio = models.CharField(max_length=16)
    quality = models.CharField(max_length=8)
    steps = models.JSONField(default=list)


class LitePlayback(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    info_hash = models.CharField(max_length=40)
    file_index = models.PositiveIntegerField()
    file_name = models.TextField()
    position_seconds = models.PositiveIntegerField(default=0)
    duration_seconds = models.PositiveIntegerField(default=0)
    finished = models.BooleanField(default=False)
    playback_run = models.PositiveBigIntegerField(default=0)
    playback_sequence = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "info_hash", "file_index"], name="lite_user_file")]
        indexes = [models.Index(fields=["user", "-updated_at"], name="lite_recent")]
