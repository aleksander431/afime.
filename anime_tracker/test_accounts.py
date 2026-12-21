import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from . import __version__
from .accounts import LOGIN_LIMIT, LOGIN_WINDOW, token_digest
from .models import AccountLink, LoginWindow


PASSWORD = "swan-maple-bay-419"
NEW_PASSWORD = "magnet-linden-ridge-542"
TEST_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def create_link(user=None, **fields):
    token = secrets.token_urlsafe(32)
    link = AccountLink.objects.create(user=user, token_hash=token_digest(token), **fields)
    return link, reverse("account-link", args=[token])


@override_settings(PASSWORD_HASHERS=TEST_HASHERS)
class AccountTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("viewer", password=PASSWORD)
        self.admin = get_user_model().objects.create_superuser("owner", password=PASSWORD)
        self.owner = Client()
        self.owner.force_login(self.admin)

    def test_invitation_from_admin_is_used_only_once(self):
        response = self.owner.post(reverse("admin:anime_tracker_accountlink_add"), {})
        self.assertContains(response, "Одноразовая ссылка готова")
        url = re.search(r"/accounts/link/([\w-]+)/", response.content.decode()).group()
        token = url.split("/")[-2]
        link = AccountLink.objects.get()
        self.assertEqual(link.token_hash, token_digest(token))

        self.assertContains(self.client.get(url), "Создать аккаунт")
        self.assertIsNone(link.used_at)
        self.assertContains(self.client.post(url, {
            "username": "viewer", "password1": PASSWORD, "password2": PASSWORD,
        }), "username")
        link.refresh_from_db()
        self.assertIsNone(link.used_at)

        for username, expected in (("new-viewer", 302), ("other-viewer", 404)):
            response = self.client.post(url, {
                "username": username, "password1": PASSWORD, "password2": PASSWORD,
            })
            self.assertEqual(response.status_code, expected)
        user = get_user_model().objects.get(username="new-viewer")
        self.assertTrue(user.check_password(PASSWORD))
        self.assertFalse(user.is_staff)
        self.assertFalse(get_user_model().objects.filter(username="other-viewer").exists())

    def test_expired_and_revoked_links_reject_registration(self):
        _, expired = create_link(expires_at=timezone.now())
        revoked, url = create_link()
        self.owner.post(reverse("admin:anime_tracker_accountlink_delete", args=[revoked.pk]), {"post": "yes"})
        for invalid in (expired, url):
            self.assertEqual(self.client.get(invalid).status_code, 404)

    def test_password_reset_closes_existing_sessions(self):
        self.client.force_login(self.user)
        response = self.owner.post(reverse("admin:anime_tracker_accountlink_add"), {"user": self.user.pk})
        self.assertContains(response, "Одноразовая ссылка готова")
        url = re.search(r"/accounts/link/[\w-]+/", response.content.decode()).group()
        visitor = Client()
        self.assertContains(visitor.get(url), "Новый пароль")
        self.assertRedirects(visitor.post(url, {
            "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD,
        }), reverse("login"), fetch_redirect_response=False)
        self.assertEqual(visitor.get(url).status_code, 404)
        self.assertRedirects(self.client.get(reverse("account")), reverse("login") + "?next=/account/")
        self.assertFalse(self.client.login(username="viewer", password=PASSWORD))
        self.assertTrue(self.client.login(username="viewer", password=NEW_PASSWORD))

    def test_disable_and_reenable_does_not_restore_old_sessions(self):
        account_url = reverse("account")
        self.client.force_login(self.user)
        other_device = Client()
        other_device.force_login(self.user)
        change = reverse("admin:auth_user_change", args=[self.user.pk])
        fields = {
            "username": self.user.username,
            "date_joined_0": self.user.date_joined.date(),
            "date_joined_1": self.user.date_joined.time(),
        }
        self.assertEqual(self.owner.post(change, fields).status_code, 302)
        self.assertRedirects(self.client.get(account_url), reverse("login") + "?next=/account/")
        self.assertFalse(self.client.login(username="viewer", password=PASSWORD))
        self.assertEqual(self.owner.post(change, {**fields, "is_active": "on"}).status_code, 302)
        self.assertRedirects(other_device.get(account_url), reverse("login") + "?next=/account/")
        self.assertTrue(self.client.login(username="viewer", password=PASSWORD))

    def test_profile_login_logout_and_admin_permissions(self):
        profile = reverse("account")
        self.assertRedirects(self.client.get(profile), reverse("login") + "?next=/account/")
        self.assertRedirects(self.client.post(reverse("login"), {
            "username": "viewer", "password": PASSWORD, "next": "https://example.com/",
        }), profile)
        response = self.client.get(profile)
        self.assertContains(response, "viewer")
        self.assertContains(response, f'href="{profile}" aria-label="Аккаунт" title="Аккаунт" aria-current="page"')
        self.assertContains(response, "Экспорт и восстановление данных")
        self.assertNotContains(response, "Открыть плеер")
        self.assertNotContains(response, "Управление аккаунтами")
        admin_profile = self.owner.get(profile)
        self.assertContains(admin_profile, "Управление аккаунтами")
        self.assertContains(admin_profile, "Интеграции")
        self.assertContains(admin_profile, f"afime · версия {__version__}")
        self.assertNotContains(response, f"afime · версия {__version__}")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.get(reverse("admin:anime_tracker_accountlink_add")).status_code, 302)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("home"))
        self.assertRedirects(self.client.get(profile), reverse("login") + "?next=/account/")

    def test_login_limit_is_shared_with_admin_and_expires(self):
        for _ in range(LOGIN_LIMIT):
            self.assertEqual(self.client.post(reverse("login"), {
                "username": "viewer", "password": "incorrect",
            }).status_code, 200)
        response = self.client.post(reverse("admin:login"), {"username": "owner", "password": PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers["Retry-After"]), 0)
        LoginWindow.objects.update(started_at=timezone.now() - LOGIN_WINDOW)
        self.assertEqual(self.client.post(reverse("login"), {
            "username": "viewer", "password": PASSWORD,
        }).status_code, 302)

    @override_settings(
        ALLOWED_HOSTS=["afime.example.com"], SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_csrf_accepts_same_https_origin_behind_proxy(self):
        client = Client(enforce_csrf_checks=True, HTTP_HOST="afime.example.com", HTTP_X_FORWARDED_PROTO="https")
        login_url = reverse("login")
        response = client.get(login_url)
        self.assertTrue(response.wsgi_request.is_secure())
        credentials = {
            "username": "viewer", "password": PASSWORD, "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }
        with self.settings(SECURE_PROXY_SSL_HEADER=None):
            plain = client.post(login_url, credentials, HTTP_ORIGIN="https://afime.example.com")
            self.assertEqual(plain.status_code, 403)
        self.assertEqual(client.post(login_url, credentials, HTTP_ORIGIN="https://other.example.com").status_code, 403)
        self.assertRedirects(
            client.post(login_url, credentials, HTTP_ORIGIN="https://afime.example.com"),
            reverse("account"),
        )

    def test_invitation_post_requires_csrf(self):
        link, url = create_link()
        csrf_client = Client(enforce_csrf_checks=True)
        fields = {
            "username": "viewer-two", "password1": PASSWORD, "password2": PASSWORD,
        }
        page = csrf_client.get(url, secure=True)
        self.assertEqual(page.headers["Referrer-Policy"], "strict-origin")
        self.assertEqual(csrf_client.post(url, fields, secure=True, HTTP_ORIGIN="https://testserver").status_code, 403)
        link.refresh_from_db()
        self.assertIsNone(link.used_at)
        fields["csrfmiddlewaretoken"] = csrf_client.cookies["csrftoken"].value
        self.assertRedirects(
            csrf_client.post(url, fields, secure=True, HTTP_REFERER="https://testserver/"), reverse("login"),
        )
        link.refresh_from_db()
        self.assertIsNotNone(link.used_at)


@override_settings(PASSWORD_HASHERS=TEST_HASHERS)
class ConcurrentInvitationTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_requests_can_create_only_one_user(self):
        _, url = create_link()
        started = Barrier(2)

        def register(username):
            close_old_connections()
            try:
                started.wait(timeout=10)
                return Client().post(url, {
                    "username": username, "password1": PASSWORD, "password2": PASSWORD,
                }).status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(register, ("first", "second"))), [302, 404])
        self.assertEqual(get_user_model().objects.count(), 1)
