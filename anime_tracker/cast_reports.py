"""Diagnostic events without media names, viewer identities or receiver URLs."""
from datetime import timedelta
from hashlib import sha256

from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.utils import timezone

from .models import CastReport


def key(pk):
    return sha256(pk.bytes).hexdigest()


def begin(grant, quality):
    try:
        CastReport.objects.create(key=key(grant.pk), audio=grant.audio or "0",
                                  quality=quality or "original")
    except DatabaseError:
        pass  # A missing report must not interrupt streaming.


def event(pk, stage, quality, status):
    identity = key(pk)
    # Store the first result per stage and status, not one write per TS segment.
    marker = f"cast-event:{identity}:{quality}:{stage}:{status}"
    if not cache.add(marker, True, 21600):
        return
    try:
        with transaction.atomic():
            row = CastReport.objects.select_for_update().filter(pk=identity).first()
            if row and len(row.steps) < 60:
                row.steps.append(dict(stage=stage, quality=quality, status=status,
                                      at=timezone.now().isoformat()))
                row.save(update_fields=["steps"])
    except DatabaseError:
        cache.delete(marker)


def recent():
    rows = CastReport.objects.filter(at__gte=timezone.now() - timedelta(days=1))
    return list(rows.order_by("-at").values("at", "quality", "audio", "steps")[:100])
