import logging
import os
import runpy
import secrets
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from axes.models import AccessAttempt
from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import NoReverseMatch, path, resolve, reverse

from cartoons.two_factor import PasswordLogin
from Ppaaaaa.admin_security import (
    PrivateFormatter, available_path, check_admin_settings,
)
from Ppaaaaa.urls import admin_patterns, public_patterns


@contextmanager
def routes(value, debug=False):
    urls = ModuleType("test_private_routes")
    with override_settings(ADMIN_PATH=value, DEBUG=debug, ROOT_URLCONF=urls):
        urls.urlpatterns = admin_patterns() + public_patterns
        yield


@override_settings(
    STAFF_2FA_REQUIRED=False,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    ADMIN_EMAIL="alerts@example.invalid",
)
class RouteTests(TestCase):
    def setUp(self):
        self.prefix = secrets.token_hex(16)
        self.creds = {"username": "artist", "password": "test-password"}
        self.user = User.objects.create_superuser(
            **self.creds, email="owner@example.invalid"
        )

    def test_priority(self):
        local = ModuleType("Ppaaaaa.local_settings")
        with patch.dict("sys.modules", {local.__name__: local}), patch.dict(
            os.environ, ADMIN_PATH=self.prefix
        ):
            source = Path(__file__).resolve().parents[2] / "Ppaaaaa"
            config = runpy.run_path(str(source / "settings.py"),
                                    run_name="Ppaaaaa.test_settings")
            self.assertEqual(config["ADMIN_PATH"], self.prefix)
            local.ADMIN_PATH = ""
            config = runpy.run_path(str(source / "settings.py"),
                                    run_name="Ppaaaaa.test_settings")
            self.assertEqual(config["ADMIN_PATH"], "")
            self.assertTrue(config["SESSION_COOKIE_SECURE"])
            self.assertTrue(config["CSRF_COOKIE_SECURE"])

    def test_disabled(self):
        for value in (None, "", "admin", "A" * 32, "x/y", 123):
            with self.subTest(value=value), routes(value):
                with self.assertRaises(NoReverseMatch):
                    reverse("admin:index")
                errors = check_admin_settings(None)
                self.assertIn("ppaaaaa.E001", [e.id for e in errors])
                self.assertEqual(self.client.get("/admin/").status_code, 404)
                self.assertEqual(self.client.get("/").status_code, 200)
                page = self.client.get(reverse("login"))
                self.assertEqual(page.status_code, 200)

    def test_conflict(self):
        with routes(self.prefix):
            existing = path(self.prefix + "/", lambda r: None)
            self.assertIsNone(available_path([existing]))
            nested = path(self.prefix + "/extra/", lambda r: None)
            self.assertIsNone(available_path([nested]))
            with self.settings(MEDIA_URL="/" + self.prefix + "/"):
                errors = check_admin_settings(None)
                self.assertIn("ppaaaaa.E001", [e.id for e in errors])
                self.assertNotIn(self.prefix, str(errors))

    def test_debug(self):
        with routes(None, debug=True):
            self.assertEqual(reverse("admin:index"), "/admin/")

    def test_old_routes(self):
        with routes(self.prefix):
            for url in (
                "/admin", "/admin/", "/admin/login/",
                "/admin-default-avatar/1/crop/",
                "/admin-default-avatar/1/save/",
            ):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("Location", response)
                self.assertNotContains(response, self.prefix, status_code=404)
            login = reverse("admin:login")
            self.assertIs(resolve(login).func.view_class, PasswordLogin)
            self.assertEqual(login, f"/{self.prefix}/login/")

    def test_return_and_rotation(self):
        with routes(self.prefix):
            page = reverse("admin:auth_user_changelist")
            response = self.client.get(page)
            login = reverse("admin:login")
            self.assertEqual(response.url, login)
            self.assertNotContains(self.client.get(login), self.prefix)
            response = self.client.post(
                login, dict(self.creds, next="https://example.invalid/")
            )
            self.assertEqual(response.url, page)
            self.assertEqual(self.client.get(page).status_code, 200)
        with routes(secrets.token_hex(16)):
            self.assertEqual(self.client.get(page).status_code, 404)
            new = self.client.get(reverse("admin:index"))
            self.assertEqual(new.status_code, 302)
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_headers_and_csrf(self):
        with routes(self.prefix):
            for name in (
                "admin:index", "admin:login", "login", "security",
                "password_reset", "second_step",
            ):
                page = self.client.get(reverse(name))
                self.assertIn("no-store", page["Cache-Control"])
                self.assertEqual(page["Referrer-Policy"], "same-origin")
                self.assertEqual(page["X-Frame-Options"], "DENY")
                self.assertEqual(page["X-Content-Type-Options"], "nosniff")
            strict = Client(enforce_csrf_checks=True)
            response = strict.post(reverse("admin:login"), self.creds)
            self.assertEqual(response.status_code, 403)
            self.assertIn("no-store", response["Cache-Control"])
            login = reverse("login")
            strict.get(login)
            data = dict(
                self.creds,
                csrfmiddlewaretoken=strict.cookies["csrftoken"].value
            )
            for origin in ("null", "https://example.invalid"):
                result = strict.post(login, data, HTTP_ORIGIN=origin)
                self.assertEqual(result.status_code, 403)

    @override_settings(
        SECURE_SSL_REDIRECT=True, SECURE_HSTS_SECONDS=3600,
        ADMIN_CSP_REPORT_ONLY=True,
    )
    def test_https(self):
        with routes(self.prefix):
            login = reverse("admin:login")
            self.assertEqual(self.client.get(login).status_code, 301)
            response = self.client.get(login, secure=True)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response["Strict-Transport-Security"], "max-age=3600"
            )
            header = response["Content-Security-Policy-Report-Only"]
            self.assertIn("script-src 'self'", header)
            self.assertNotIn("Content-Security-Policy", response)
            self.assertNotRegex(
                response.content.decode(),
                r"""<script[^>]+src=["'](https?:)?//"""
            )

    def test_logs(self):
        with routes(self.prefix):
            login = reverse("admin:login")
            with self.captureOnCommitCallbacks(execute=True):
                for _ in range(5):
                    self.client.post(login, dict(self.creds, password="wrong"))
            for attempt in AccessAttempt.objects.all():
                self.assertNotIn(self.prefix, attempt.path_info)
            self.assertTrue(mail.outbox)
            self.assertNotIn(self.prefix, mail.outbox[0].body)
            record = logging.makeLogRecord({"msg": "Error %s", "args": (
                login,
            )})
            self.assertNotIn(self.prefix, PrivateFormatter().format(record))

    def test_public_pages(self):
        with routes(self.prefix):
            for url in ("/", "/robots.txt", "/sitemap.xml", reverse("login")):
                response = self.client.get(url)
                if not response.streaming:
                    self.assertNotIn(self.prefix.encode(), response.content)
