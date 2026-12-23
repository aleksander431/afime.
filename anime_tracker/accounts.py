import hashlib
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import SESSION_KEY, get_user_model, logout
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .models import AccountAccess, AccountLink, CalendarPreference, LoginWindow
from .notice_delivery import episodes_enabled
from . import __version__, preferences
from .schedule import CalendarTimezoneForm, saved_timezone, timezone_choices
from .sequel_delivery import sequels_enabled


SESSION_VERSION = "account_session_version"
LOGIN_LIMIT = 20
LOGIN_WINDOW = timedelta(minutes=10)


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_version(user_id):
    version = AccountAccess.objects.filter(user_id=user_id).values_list("session_version", flat=True).first()
    return version or 0


def remember_session_version(sender, request, user, **kwargs):
    account = get_user_model().objects.filter(
        pk=user.pk, is_active=True, password=user.password,
    ).values_list("accountaccess__session_version").first()
    if account is None:
        logout(request)
        return
    request.session[SESSION_VERSION] = account[0] or 0


class SessionAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user_id = request.session.get(SESSION_KEY)
        if user_id is not None and request.session.get(SESSION_VERSION, 0) != session_version(user_id):
            logout(request)
        return self.get_response(request)


class LoginThrottleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if request.method != "POST" or request.resolver_match.view_name not in {"login", "admin:login"}:
            return None
        ip = request.META.get("REMOTE_ADDR", "")
        client = salted_hmac("afime.login_ip", ip, algorithm="sha256").hexdigest()
        now = timezone.now()
        with transaction.atomic():
            window, _ = LoginWindow.objects.select_for_update().get_or_create(
                client=client, defaults={"started_at": now},
            )
            if now - window.started_at >= LOGIN_WINDOW:
                window.started_at = now
                window.attempts = 0
            if window.attempts >= LOGIN_LIMIT:
                wait = int((window.started_at + LOGIN_WINDOW - now).total_seconds()) + 1
            else:
                window.attempts += 1
                window.save(update_fields=["attempts", "started_at"])
                return None
        response = render(request, "accounts/throttled.html", status=429)
        response.headers["Retry-After"] = str(wait)
        response.headers["Cache-Control"] = "no-store"
        return response


@never_cache
@login_required
@require_safe
def profile(request):
    if settings.LITE:
        return render(request, "accounts/profile.html", {"app_version": __version__})
    form = CalendarTimezoneForm(initial={"zone": saved_timezone(request.user)})
    return profile_page(request, form)


def profile_page(request, form, status=200):
    prefs = preferences.current(request.user)
    return render(request, "accounts/profile.html", {
        "app_version": __version__,
        "last_studio": dict(preferences.CHOICES["studio"]).get(prefs.last_studio) if prefs.last_studio else "",
        "playback": prefs, "choices": preferences.CHOICES,
        "mark_on_end": prefs.mark_on_end, "timezone_form": form,
        "timezones": timezone_choices(), "new_episode_notifications": episodes_enabled(request.user),
        "sequel_notifications": sequels_enabled(request.user),
    }, status=status)


@never_cache
@login_required
@require_POST
def set_timezone(request):
    form = CalendarTimezoneForm(request.POST)
    if not form.is_valid():
        return profile_page(request, form, status=400)
    name = form.cleaned_data["zone"]
    if name:
        CalendarPreference.objects.update_or_create(user=request.user, defaults={"timezone": name})
    else:
        CalendarPreference.objects.filter(user=request.user).delete()
    messages.success(request, "Часовой пояс сохранён.")
    return redirect("account")


def account_link_form(request, token, lock=False):
    links = AccountLink.objects.filter(token_hash=token_digest(token), used_at__isnull=True)
    if lock:
        links = links.select_for_update()
    link = links.first()
    if link is None or link.expires_at <= timezone.now():
        return None, None
    data = request.POST if request.method == "POST" else None
    if link.user_id is None:
        return link, UserCreationForm(data)

    users = get_user_model().objects
    if lock:
        users = users.select_for_update()
    user = users.filter(pk=link.user_id, is_active=True).first()
    if user is None:
        return None, None
    return link, SetPasswordForm(user, data)


@never_cache
@require_http_methods(["GET", "POST"])
def redeem_link(request, token):
    if len(token) != 43:
        raise Http404
    if request.method == "POST":
        with transaction.atomic():
            link, form = account_link_form(request, token, lock=True)
            if form is not None and form.is_valid():
                try:
                    with transaction.atomic():
                        form.save()
                except IntegrityError:
                    if link.user_id or not get_user_model().objects.filter(
                        username__iexact=form.cleaned_data["username"],
                    ).exists():
                        raise
                    form.add_error("username", "Это имя уже занято.")
                else:
                    link.used_at = timezone.now()
                    link.save(update_fields=["used_at"])
                    response = redirect("login")
                    response.headers["Referrer-Policy"] = "no-referrer"
                    return response
    else:
        link, form = account_link_form(request, token)

    response = render(
        request, "accounts/redeem.html",
        {"form": form, "reset": bool(link and link.user_id)},
        status=200 if link else 404,
    )
    # Keep the invitation URL private while allowing an origin on the form POST.
    response.headers["Referrer-Policy"] = "strict-origin" if form is not None else "no-referrer"
    return response
