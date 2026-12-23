from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from .models import Notification, NotificationPreference
from .schedule import display_timezone
from .shikimori import positive_id


def unread_for(user):
    return Notification.objects.filter(user=user, read_at__isnull=True)


def navigation(request):
    if settings.LITE:
        return {"lite": True, "lite_search": settings.LITE_SEARCH}
    if request.user.is_authenticated:
        return {"unread_notice_count": unread_for(request.user).count()}
    return {}


@never_cache
@login_required
@require_safe
def inbox(request):
    notices = Notification.objects.filter(user=request.user).select_related("anime")
    if request.headers.get("X-Afime-Fragment") == "notice-preview":
        with timezone.override(display_timezone(request)[0]):
            return render(request, "notifications/preview.html", {"notices": notices[:5]})
    page = Paginator(notices, 24).get_page(request.GET.get("page"))
    zone, auto_timezone = display_timezone(request)
    with timezone.override(zone):
        return render(request, "notifications/inbox.html", {
            "notice_page": page, "auto_timezone": auto_timezone,
        })


@never_cache
@login_required
@require_POST
def read(request, notification_id, open_anime=False):
    if not positive_id(notification_id):
        raise Http404
    notice = get_object_or_404(Notification, pk=notification_id, user=request.user)
    unread_for(request.user).filter(pk=notice.pk).update(read_at=timezone.now())
    if open_anime:
        target = reverse("anime-detail", args=[notice.anime_id])
        return redirect(target if notice.stage is not None else target + "#my-episodes")
    return inbox_return(request)


@never_cache
@login_required
@require_POST
def read_all(request):
    unread_for(request.user).update(read_at=timezone.now())
    return inbox_return(request)


def inbox_return(request):
    if request.headers.get("X-Afime-Fragment") == "list-action":
        return JsonResponse({"unread_count": unread_for(request.user).count()})
    page = positive_id(request.POST.get("page"))
    return redirect(reverse("notifications") + (f"?page={page}" if page and page > 1 else ""))


@never_cache
@login_required
@require_POST
def preference(request):
    topic = request.POST.get("topic")
    if topic == "all":
        fields = ("new_episodes", "sequels")
    elif topic == "sequels":
        fields = ("sequels",)
    else:
        fields = ("new_episodes",)
    NotificationPreference.objects.update_or_create(
        user=request.user, defaults={field: request.POST.get(field) == "1" for field in fields},
    )
    messages.success(request, "Настройки уведомлений сохранены.")
    return redirect("account")
