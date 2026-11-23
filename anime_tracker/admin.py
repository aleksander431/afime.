import secrets

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.db.models import F
from django.template.response import TemplateResponse
from django.urls import reverse

from .accounts import token_digest
from .models import AccountAccess, AccountLink


@admin.register(AccountLink)
class AccountLinkAdmin(admin.ModelAdmin):
    list_display = ("__str__", "expires_at", "used_at")
    readonly_fields = ("created_at", "expires_at", "used_at")
    ordering = ("-created_at",)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "user")
        return self.readonly_fields

    def save_model(self, request, obj, form, change):
        if not change:
            obj.issued_token = secrets.token_urlsafe(32)
            obj.token_hash = token_digest(obj.issued_token)
        super().save_model(request, obj, form, change)

    def response_add(self, request, obj, post_url_continue=None):
        path = reverse("account-link", kwargs={"token": obj.issued_token})
        response = TemplateResponse(request, "admin/account_link_issued.html", {
            **self.admin_site.each_context(request),
            "title": "Одноразовая ссылка готова",
            "issued_url": request.build_absolute_uri(path),
            "expires_at": obj.expires_at,
        })
        response.headers["Referrer-Policy"] = "no-referrer"
        return response


User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class LocalUserAdmin(UserAdmin):
    def get_readonly_fields(self, request, obj=None):
        if obj == request.user:
            return (*self.readonly_fields, "is_active")
        return self.readonly_fields

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and "is_active" in form.changed_data and not obj.is_active:
            access, created = AccountAccess.objects.get_or_create(user=obj)
            if not created:
                AccountAccess.objects.filter(pk=access.pk).update(session_version=F("session_version") + 1)
