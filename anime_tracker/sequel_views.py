from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.utils.dateparse import parse_datetime

from . import library, sequel_sync
from .list_paging import editable_batch
from .models import Anime, ListEntry, SequelProgress, SequelSubscription, SyncState, ViewingStatus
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
    fragment = request.headers.get("X-Afime-Fragment") == "sequels"
    items, has_next = editable_batch(request, page) if fragment else (page.object_list, page.has_next())
    next_page = f"?page={page.number + 1}" if has_next else None
    context = {"sequel_page": items, "next_page": next_page, "list_start": max(0, page.start_index() - 1)}
    if fragment:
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
    if action not in {"0", "1", "undo"}:
        return HttpResponseBadRequest("Укажи действие для подписки.")
    now = timezone.now()
    created = False
    inline = request.headers.get("X-Afime-Fragment") == "list-action"
    with transaction.atomic():
        anime = get_object_or_404(Anime.objects.select_for_update(no_key=True), pk=anime_id)
        if action == "undo":
            undo = request.session.get("sequel_undo", {})
            if undo.get("anime") != anime.pk or undo.get("owner") != request.user.pk:
                return HttpResponseBadRequest("Отмена больше недоступна.")
            restored, added = SequelSubscription.objects.get_or_create(user=request.user, anime=anime, defaults={
                "created_at": parse_datetime(undo["created_at"]), "baseline_ready": undo["baseline_ready"],
            })
            if added:
                SequelProgress.objects.bulk_create([
                    SequelProgress(subscription=restored, sequel_id=sequel_id, stage=stage)
                    for sequel_id, stage in undo["stages"]
                ])
            request.session.pop("sequel_undo", None)
        elif action == "1":
            watched = ListEntry.objects.select_for_update().filter(
                user=request.user, anime=anime, status=ViewingStatus.COMPLETED,
            ).first()
            if watched is None and not SequelSubscription.objects.filter(user=request.user, anime=anime).exists():
                return HttpResponseForbidden("Сначала отметь сезон просмотренным.")
            created = subscribe(request.user, anime, now)
        else:
            subscription = SequelSubscription.objects.select_for_update().filter(user=request.user, anime=anime).first()
            if subscription:
                if inline:
                    request.session["sequel_undo"] = {
                        "anime": anime.pk, "owner": request.user.pk, "created_at": subscription.created_at.isoformat(),
                        "baseline_ready": subscription.baseline_ready,
                        "stages": list(subscription.stages.values_list("sequel_id", "stage")),
                    }
                subscription.delete()
    if created:
        sequel_sync.refresh(now, animes=Anime.objects.filter(pk=anime_id), batches=1)

    if inline:
        return HttpResponse(status=204)

    if request.headers.get("X-Afime-Fragment") == "personal":
        response = render(request, "library/actions.html", {
            "anime": anime, **library.personal_context(request.user, anime),
        })
        response.headers["X-Afime-Fragment"] = "personal"
        return response
    if request.POST.get("back") == "sequels":
        return redirect("sequels")
    return redirect(reverse("anime-detail", args=[anime_id]) + "#my-anime")
