from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Sum
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import dubs, playback, schedule
from .models import Anime, AnimeRating, LitePlayback, WatchHistory


@never_cache
@login_required
@require_POST
def forget(request, pk):
    model = LitePlayback if settings.LITE else WatchHistory
    model.objects.filter(user=request.user, pk=pk).delete()
    return redirect("history")


@never_cache
@login_required
@require_GET
def history(request):
    if settings.LITE:
        from .lite import library
        return library(request, history=True)
    zone, auto = schedule.display_timezone(request)
    visits = WatchHistory.objects.filter(user=request.user)
    period = request.GET.get("period", "")
    if period in ("7", "30", "365"):
        visits = visits.filter(updated_at__gte=timezone.now() - timedelta(days=int(period)))
    else:
        period = ""
    total = visits.aggregate(total=Sum("seconds"))["total"] or 0
    genre_counts = Counter()
    for tags in Anime.objects.filter(pk__in=visits.values("anime_id")).values_list("genres", flat=True):
        genre_counts.update(tag["name"] for tag in tags if tag.get("kind") != "theme")
    studios = visits.exclude(studio="").values("studio").annotate(n=Count("pk")).order_by("-n", "studio")[:3]
    page = Paginator(visits.select_related("anime").order_by("-updated_at", "-pk"), 24).get_page(request.GET.get("page"))
    records = {(item.state.anime_id, item.number): item.pk for item in playback.resumable(request.user).filter(
        state__anime_id__in=[visit.anime_id for visit in page],
    ).select_related("state")}
    for visit in page:
        visit.position_label = playback.format_position(visit.position)
        visit.dub = dubs.STUDIOS.get(visit.studio, [""])[0]
        visit.resume_id = records.get((visit.anime_id, visit.number))
    with timezone.override(zone):
        return render(request, "accounts/history.html", {
            "page": page, "period": period, "auto_timezone": auto,
            "genres": [name for name, _ in genre_counts.most_common(3)],
            "studios": [dubs.STUDIOS[row["studio"]][0] for row in studios if row["studio"] in dubs.STUDIOS],
            "hours": total // 3600, "minutes": total // 60 % 60,
            "titles": visits.values("anime_id").distinct().count(),
            "episodes": visits.values("anime_id", "number").distinct().count(),
            "rating": AnimeRating.objects.filter(user=request.user).aggregate(avg=Avg("value"))["avg"],
            "periods": [("", "Всё время"), ("7", "Неделя"), ("30", "30 дней"), ("365", "Год")],
        })
