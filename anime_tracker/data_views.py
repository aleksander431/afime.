from secrets import token_urlsafe
from time import time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from . import personal_data


DRAFT_KEY = "personal_data_import"
DRAFT_SECONDS = 30 * 60


@never_cache
@login_required
@require_safe
def download(request):
    response = JsonResponse(personal_data.export(request.user), json_dumps_params={"ensure_ascii": False})
    response.headers["Content-Disposition"] = 'attachment; filename="afime-personal.json"'
    return response


def page(request, draft=None, error="", status=200):
    preview = personal_data.preview(request.user, draft["data"]) if draft else None
    return render(request, "accounts/personal_data.html", {
        "preview": preview, "draft_token": draft["token"] if draft else "", "error": error,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def manage(request):
    draft = request.session.get(DRAFT_KEY)
    if draft and (draft["owner"] != request.user.pk or draft["expires"] < time()):
        request.session.pop(DRAFT_KEY, None)
        draft = None
    if request.method != "POST":
        return page(request, draft)

    action = request.POST.get("action")
    if action == "preview":
        request.session.pop(DRAFT_KEY, None)
        upload = request.FILES.get("backup")
        if not upload:
            return page(request, error="Выберите файл экспорта afime.", status=400)
        try:
            data = personal_data.decode(upload)
        except ValueError as error:
            return page(request, error=str(error), status=400)
        request.session[DRAFT_KEY] = {
            "data": data, "token": token_urlsafe(24), "owner": request.user.pk, "expires": time() + DRAFT_SECONDS,
        }
        return redirect("account-data")

    if action not in ("restore", "cancel"):
        return page(request, draft, error="Выберите действие.", status=400)
    if not draft or request.POST.get("token") != draft["token"]:
        return page(request, draft, error="Предпросмотр устарел. Проверьте файл ещё раз.", status=409)
    if action == "restore":
        personal_data.restore(request.user, draft["data"])
        messages.success(request, "Восстановление завершено. Существующие записи сохранены.")
    request.session.pop(DRAFT_KEY, None)
    return redirect("account-data")
