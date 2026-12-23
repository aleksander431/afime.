"""Minute snapshots for the single Uvicorn worker."""
import asyncio
import logging
from collections import Counter
from datetime import timedelta
from threading import Lock

import psutil
from django.db import connections, transaction
from django.utils import timezone

from .models import CastReport, ServerSample

CAST_MESSAGES = {
    "cast_none": "afime не зафиксировал запрос видео. Проверьте доступ к сайту с телевизора.",
    "cast_options": "До afime дошёл только предварительный запрос OPTIONS.",
    "cast_head": "Телевизор запросил только заголовки видео.",
    "cast_master": "afime отдал главный плейлист. Запросов дорожек пока нет.",
    "cast_playlist": "afime отдал плейлист дорожки. Запросов сегментов пока нет.",
    "cast_segment": "afime начал отдавать видео. Попробуйте выбрать 720p.",
    "cast_wait": "На момент ошибки afime ещё готовил ответ.",
    "cast_http": "afime вернул ошибку при загрузке видео.",
}
MESSAGES = {
    **{code: "Google Cast · " + message for code, message in CAST_MESSAGES.items()},
    "fallback": "Ошибка VAAPI, повтор на процессоре",
    "busy": "Заняты все слоты перекодирования",
    "hls": "Не удалось подготовить поток HLS",
    "network": "Плеер потерял доступ к видео",
    "decode": "Ошибка декодирования в браузере",
    "format": "Источник недоступен или формат не поддерживается",
}
_counts = Counter()
_lock = Lock()


def record(code):
    if code in MESSAGES:
        with _lock:
            _counts[code] += 1


def sample():
    from . import transcoding, viewing

    cpu = ram = None
    try:
        cpu = psutil.cpu_percent(interval=0.15)
        memory = psutil.virtual_memory()
        ram = round(100 * (1 - memory.available / memory.total), 1)
    except (OSError, psutil.Error):
        pass
    with _lock:
        issues = _counts.copy()
    now = timezone.now()
    with transaction.atomic():
        ServerSample.objects.create(at=now, cpu=cpu, ram=ram, gpu=transcoding.gpu_busy(),
                                    viewers=len(viewing.active()), issues=dict(issues))
        CastReport.objects.filter(at__lt=now - timedelta(days=1)).delete()
        ServerSample.objects.filter(at__lt=now - timedelta(days=1)).delete()
    with _lock:
        _counts.subtract(issues)
        for code in issues:
            if not _counts[code]:
                del _counts[code]


def collect():
    try:
        sample()
    except Exception as exc:
        logging.getLogger(__name__).warning("Monitoring unavailable (%s)", type(exc).__name__)
    finally:
        connections.close_all()


async def lifespan(receive, send):
    await receive()
    await send({"type": "lifespan.startup.complete"})
    shutdown = asyncio.create_task(receive())
    try:
        while not shutdown.done():
            await asyncio.to_thread(collect)
            await asyncio.wait([shutdown], timeout=60)
        await send({"type": "lifespan.shutdown.complete"})
    finally:
        shutdown.cancel()
