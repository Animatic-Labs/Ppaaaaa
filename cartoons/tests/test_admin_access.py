from datetime import timedelta
from unittest.mock import patch

import pyotp
from cryptography.fernet import Fernet
from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cartoons.models import RateLimitEvent, SecondFactor, StaffSession


@override_settings(
    STAFF_2FA_REQUIRED=True,
    LOGIN_IP_LIMIT_ENABLED=True,
    TOTP_KEY=Fernet.generate_key().decode(),
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    ADMIN_EMAIL="alerts@example.invalid",
)
class AccessTests(TestCase):
    def setUp(self):
        self.creds = {"username": "owner", "password": "test-password"}
        self.user = User.objects.create_superuser(
            **self.creds, email="owner@example.invalid"
        )
        self.admin = reverse("admin:index")
        self.verify = reverse("second_step")
        self.security = reverse("security")

    def enroll(self):
        self.client.post(reverse("login"), self.creds)
        self.assertNotIn("_auth_user_id", self.client.session)
        page = self.client.get(self.verify)
        otp = pyotp.TOTP(page.context["manual"])
        response = self.client.post(
            self.verify, {"action": "confirm", "code": otp.now()}
        )
        return response.context["codes"]

    def test_owner(self):
        codes = self.enroll()
        self.assertEqual(self.client.get(self.admin).status_code, 200)
        browser = Client()
        browser.post(reverse("admin:login"), self.creds)
        self.assertNotContains(browser.get(self.verify), 'name="trust"')
        response = browser.post(self.verify, {"code": codes[0], "trust": "1"})
        self.assertNotIn("trusted", response.cookies)
        self.assertEqual(browser.get(self.admin).status_code, 200)
        user_admin = admin.site._registry[User]
        with self.assertRaises(PermissionDenied):
            user_admin.delete_queryset(None, User.objects.all())
        self.user.is_active = False
        with self.assertRaises(PermissionDenied):
            user_admin.save_model(None, self.user, None, True)
        with self.assertRaises(PermissionDenied):
            user_admin.delete_model(None, self.user)
        self.assertTrue(User.objects.get(pk=self.user.pk).is_active)

    def test_replace(self):
        codes = self.enroll()
        old = SecondFactor.objects.get().pk
        data = dict(self.creds, action="disable", code=codes[0])
        response = self.client.post(self.security, data)
        self.assertEqual(response.status_code, 403)
        data["action"] = "replace"
        page = self.client.post(self.security, data)
        otp = pyotp.TOTP(page.context["manual"])
        self.assertTrue(SecondFactor.objects.filter(pk=old).exists())
        self.client.post(self.security, {"action": "confirm", "code": "x"})
        self.assertTrue(SecondFactor.objects.filter(pk=old).exists())
        self.client.post(
            self.security, {"action": "confirm", "code": otp.now()}
        )
        self.assertFalse(SecondFactor.objects.filter(pk=old).exists())
        self.assertEqual(self.client.get(self.admin).status_code, 200)

    def test_moderator(self):
        User.objects.update(is_superuser=False)
        self.enroll()
        self.assertEqual(self.client.get(self.security).status_code, 200)
        for url in [
            self.admin, reverse("admin:autocomplete"),
            reverse("admin:password_change"),
            reverse("admin:auth_user_changelist"),
            reverse("admin:auth_user_history", args=[self.user.pk]),
            reverse("admin:cartoons_accountaccesslog_shared_ips"),
            reverse("admin:cartoons_securityevent_changelist"),
            reverse("admin_default_avatar_crop", args=[1]),
            reverse("set_default_avatar", args=[1]),
        ]:
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url).status_code, 403)
        User.objects.update(is_superuser=True)
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_role_change_during_login(self):
        self.client.post(reverse("login"), self.creds)
        User.objects.update(is_superuser=False)
        self.assertRedirects(self.client.get(self.verify), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_expired_challenge(self):
        self.client.post(reverse("login"), self.creds)
        future = timezone.now().timestamp() + 301
        with patch("django.core.signing.time.time", return_value=future):
            response = self.client.get(self.verify)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_previous_session(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_group_change(self):
        self.enroll()
        self.user.groups.add(Group.objects.create(name="new"))
        self.assertEqual(self.client.get(self.security).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_old_trust(self):
        codes = self.enroll()
        other = Client()
        with self.settings(STAFF_2FA_REQUIRED=False):
            other.post(reverse("login"), self.creds)
            other.post(self.verify, {"code": codes[0], "trust": "1"})
            other.post(reverse("logout"))
        self.assertTrue(other.cookies["trusted"].value)
        response = other.post(reverse("login"), self.creds)
        self.assertEqual(response.url, self.verify)
        self.assertFalse(other.cookies["trusted"].value)
        self.assertNotIn("_auth_user_id", other.session)

    def test_regular_trust(self):
        codes = self.enroll()
        User.objects.update(is_staff=False, is_superuser=False)
        other = Client()
        other.post(reverse("login"), self.creds)
        other.post(self.verify, {"code": codes[0], "trust": "1"})
        other.post(reverse("logout"))
        other.post(reverse("login"), self.creds)
        self.assertIn("_auth_user_id", other.session)
        self.assertEqual(other.get(self.admin).status_code, 403)

    def test_reset_requires_new_enrollment(self):
        self.enroll()
        call_command("reset_2fa", self.user.pk, username=self.user.username)
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        self.client.post(reverse("admin:login"), self.creds)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        self.assertContains(self.client.get(self.verify), "data:image/png")

    def test_inactive_session(self):
        self.enroll()
        User.objects.update(is_active=False)
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        User.objects.update(is_active=True)
        self.assertEqual(self.client.get(self.admin).status_code, 302)

    def test_freshness(self):
        self.enroll()
        StaffSession.objects.update(
            verified_at=timezone.now() - timedelta(seconds=301)
        )
        response = self.client.get(self.admin)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("confirm_admin"))
        self.assertEqual(self.client.get(self.security).status_code, 200)

    def test_missing_key(self):
        with self.settings(TOTP_KEY=""):
            self.client.post(reverse("login"), self.creds)
            self.assertEqual(self.client.get(self.verify).status_code, 503)
            self.assertNotIn("_auth_user_id", self.client.session)

    def wrong(self, name, ip, route="login"):
        return self.client.post(
            reverse(route), {"username": name, "password": "bad"},
            REMOTE_ADDR=ip, HTTP_X_FORWARDED_FOR="192.0.2.99",
        )

    def test_axes_pair(self):
        ip = "192.0.2.1"
        for _ in range(4):
            self.assertEqual(self.wrong("owner", ip).status_code, 200)
        response = self.wrong("owner", ip, "admin:login")
        self.assertIn(response.status_code, (403, 429))
        self.assertEqual(self.wrong("other", ip).status_code, 200)
        self.assertEqual(self.wrong("owner", "192.0.2.2").status_code, 200)
        from axes.models import AccessAttempt

        AccessAttempt.objects.update(
            attempt_time=timezone.now() - timedelta(hours=2)
        )
        self.assertEqual(self.wrong("owner", ip).status_code, 200)

    def test_ip_limit(self):
        ip = "192.0.2.1"
        events = RateLimitEvent.objects
        blocks = events.filter(key__startswith="login-block:")
        for i in range(19):
            self.assertEqual(self.wrong(str(i), ip).status_code, 200)
        self.assertFalse(blocks.exists())
        self.assertEqual(
            self.wrong("last", ip, "admin:login").status_code, 200
        )
        self.assertEqual(blocks.count(), 1)
        attempts = events.filter(key__startswith="login-ip:")
        self.assertEqual(attempts.count(), 20)
        self.assertEqual(self.wrong("new", ip, "admin:login").status_code, 429)
        self.assertEqual(attempts.count(), 20)
        self.assertEqual(self.wrong("new", "192.0.2.2").status_code, 200)
        RateLimitEvent.objects.update(
            created_at=timezone.now() - timedelta(minutes=11)
        )
        self.assertEqual(self.wrong("new", ip).status_code, 200)

    def test_distributed_alert(self):
        self.enroll()
        self.client.logout()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            for i in range(11):
                self.wrong("owner", f"192.0.2.{i % 3 + 1}")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        response = self.client.post(
            reverse("admin:login"), self.creds, REMOTE_ADDR="192.0.2.50"
        )
        self.assertRedirects(response, self.verify)
        self.assertNotIn("_auth_user_id", self.client.session)
        attempts = RateLimitEvent.objects.filter(key__startswith="login-ip:")
        before = attempts.count()
        self.client.post(
            self.verify, {"code": "invalid"}, REMOTE_ADDR="192.0.2.50"
        )
        self.assertEqual(SecondFactor.objects.get(user=self.user).failures, 1)
        self.assertEqual(attempts.count(), before)

    def test_reset_response(self):
        url = reverse("password_reset")
        known = self.client.post(url, {"email": self.user.email})
        unknown = self.client.post(url, {"email": "unknown@example.invalid"})
        self.assertEqual(known.status_code, 302)
        self.assertEqual(known.url, unknown.url)
