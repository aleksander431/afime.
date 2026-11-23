from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import library, sequel_sync
from .models import Anime, ListEntry, SequelSubscription, SyncState, ViewingStatus
from .schedule import display_timezone
from .sequel_delivery import direct_relations, subscribe
from .shikimori import positive_id


@never_cache
@login_required
@require_safe
def subscriptions(request):
    personal = SequelSubscription.objects.filter(user=request.user).select_related("anime").order_by(
        "-created_at", "-pk",
    ).prefetch_related(Prefetch("anime__relations", queryset=direct_relations(), to_attr="direct_sequels"))
    page = Paginator(personal, 24).get_page(request.GET.get("page"))
    next_page = f"?page={page.next_page_number()}" if page.has_next() else None
    context = {"sequel_page": page, "next_page": next_page}
    if request.headers.get("X-Afime-Fragment") == "sequels":
        response = render(request, "sequels/batch.html", context)
        response.headers["X-Afime-Fragment"] = "sequels"
        return response

    sync = SyncState.objects.filter(pk=sequel_sync.JOB).first() if page.object_list else None
    zone, auto_timezone = display_timezone(request)
    with timezone.override(zone):
        return render(request, "sequels/index.html", {
            **context, "sequel_sync": sync, "auto_timezone": auto_timezone,
        })


@never_cache
@login_required
@require_POST
def change(request, anime_id):
    if not positive_id(anime_id):
        raise Http404
    action = request.POST.get("follow")
    if action not in {"0", "1"}:
        return HttpResponseBadRequest("Укажи действие для подписки.")
    now = timezone.now()
    created = False
    with transaction.atomic():
        anime = get_object_or_404(Anime.objects.select_for_update(no_key=True), pk=anime_id)
        if action == "1":
            watched = ListEntry.objects.select_for_update().filter(
                user=request.user, anime=anime, status=ViewingStatus.COMPLETED,
            ).first()
            if watched is None and not SequelSubscription.objects.filter(user=request.user, anime=anime).exists():
                return HttpResponseForbidden("Сначала отметь сезон просмотренным.")
            created = subscribe(request.user, anime, now)
        else:
            SequelSubscription.objects.filter(user=request.user, anime=anime).delete()
    if created:
        sequel_sync.refresh(now, animes=Anime.objects.filter(pk=anime_id), batches=1)

    if request.headers.get("X-Afime-Fragment") == "personal":
        response = render(request, "library/actions.html", {
            "anime": anime, **library.personal_context(request.user, anime),
        })
        response.headers["X-Afime-Fragment"] = "personal"
        return response
    if request.POST.get("back") == "sequels":
        return redirect("sequels")
    return redirect(reverse("anime-detail", args=[anime_id]) + "#my-anime")
