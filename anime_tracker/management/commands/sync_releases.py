from math import ceil
from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections
from django.utils import timezone

from ... import sequel_sync
from ...models import PlayerContext
from ...release_sync import followed_animes, refresh


class Command(BaseCommand):
    help = "Обновляет расписание и продолжения из Shikimori."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Выполнить одну проверку и завершиться.")

    def handle(self, *args, once=False, **options):
        while True:
            if not once:
                close_old_connections()
            now = timezone.now()
            try:
                PlayerContext.objects.filter(expires__lt=now).delete()
                schedule = refresh(followed_animes(), now, batches=4)
                self.stdout.write(f"{now.isoformat()} Shikimori. Обновлено тайтлов: {schedule.checked}. {schedule.problem}".rstrip())
                sequels = sequel_sync.refresh(timezone.now())
                self.stdout.write(f"{now.isoformat()} Продолжения. Проверено подписанных тайтлов: {sequels.checked}. {sequels.problem}".rstrip())
                delay = min(
                    self.delay_for(schedule, settings.RELEASE_SYNC_INTERVAL_SECONDS),
                    self.delay_for(sequels, settings.SEQUEL_SYNC_INTERVAL_SECONDS),
                )
            except DatabaseError:
                if once:
                    raise CommandError("База данных синхронизации недоступна.") from None
                self.stderr.write(f"{now.isoformat()} База данных синхронизации недоступна.")
                delay = 60
            else:
                if once:
                    return
            sleep(delay)

    @staticmethod
    def delay_for(result, interval):
        if result.retry_at:
            return max(1, ceil((result.retry_at - timezone.now()).total_seconds()))
        return 60 if result.remaining else interval
