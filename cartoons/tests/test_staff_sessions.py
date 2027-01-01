from datetime import timedelta
from uuid import uuid4

import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import Group, User
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cartoons.models import StaffSession


@override_settings(
    STAFF_2FA_REQUIRED=True,
    TOTP_KEY=Fernet.generate_key().decode(),
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class StaffTests(TestCase):
    def setUp(self):
        self.creds = {"username": "owner", "password": "test-password"}
        self.user = User.objects.create_superuser(
            **self.creds, email="owner@example.invalid"
        )
        self.admin = reverse("admin:index")
        self.security = reverse("security")
        self.confirm = reverse("confirm_admin")
        self.client.post(reverse("login"), self.creds)
        verify = reverse("second_step")
        key = self.client.get(verify).context["manual"]
        result = self.client.post(
            verify, {"action": "confirm", "code": pyotp.TOTP(key).now()}
        )
        self.codes = result.context["codes"]
        self.row = StaffSession.objects.get()

    def other(self):
        client = Client()
        client.post(reverse("login"), self.creds)
        client.post(reverse("second_step"), {"code": self.codes.pop()})
        return client

    def change(self, **fields):
        StaffSession.objects.filter(pk=self.row.pk).update(**fields)
        self.row.refresh_from_db()

    def test_once_and_exit(self):
        key = self.client.session.session_key
        with self.captureOnCommitCallbacks(execute=True):
            self.assertContains(
                self.client.get(self.admin), "Выйти из админки"
            )
            self.assertContains(self.client.get(self.admin), "admin-timeout")
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn(reverse("admin:index"), mail.outbox[0].body)
        self.assertNotEqual(key, self.client.session.session_key)
        self.client.post(reverse("close_admin"))
        self.assertEqual(self.client.get(self.security).status_code, 200)
        self.assertEqual(self.client.get(self.admin).url, self.confirm)
        self.assertEqual(
            self.client.post(self.confirm, {"code": "bad"}).status_code, 200
        )
        self.assertEqual(self.client.get(self.admin).url, self.confirm)
        response = self.client.post(self.confirm, {"code": self.codes.pop()})
        self.assertEqual(response.url, self.admin)
        self.assertEqual(self.client.get(self.admin).status_code, 200)
        self.client.post(reverse("logout"))
        self.row.refresh_from_db()
        self.assertIsNotNone(self.row.revoked_at)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_idle(self):
        self.client.get(self.admin)
        now = timezone.now()
        stamp = now - timedelta(minutes=29)
        self.change(admin_started_at=stamp, admin_last_seen_at=stamp)
        status = reverse("admin_status")
        self.assertLessEqual(self.client.get(status).json()["seconds"], 60)
        self.client.get(self.security, REMOTE_ADDR="192.0.2.19")
        self.client.get(self.admin, HTTP_SEC_FETCH_DEST="empty")
        self.row.refresh_from_db()
        self.assertEqual(self.row.admin_last_seen_at, stamp)
        extend = reverse("extend_admin")
        self.assertGreater(self.client.post(extend).json()["seconds"], 1700)
        self.change(admin_last_seen_at=now - timedelta(minutes=30))
        self.assertEqual(self.client.post(extend).status_code, 403)
        self.assertEqual(self.client.get(self.admin).url, self.confirm)
        self.assertEqual(self.client.get(self.security).status_code, 200)

    def test_absolute_limit_and_expired_post(self):
        self.client.get(self.admin)
        now = timezone.now()
        self.change(
            admin_started_at=now - timedelta(hours=8) + timedelta(seconds=90)
        )
        result = self.client.post(reverse("extend_admin")).json()
        self.assertFalse(result["extendable"])
        self.assertLessEqual(result["seconds"], 90)
        self.change(admin_started_at=now - timedelta(hours=8))
        url = reverse("admin:auth_group_add")
        response = self.client.post(url, {"name": "do-not-replay"})
        self.assertEqual(response.url, self.confirm)
        self.assertNotIn("do-not-replay", str(dict(self.client.session)))
        self.client.post(self.confirm, {"code": self.codes.pop()}, follow=True)
        self.assertFalse(Group.objects.exists())

    def test_permission_change_requires_fresh_code(self):
        self.client.get(self.admin)
        self.change(confirmed_at=timezone.now() - timedelta(minutes=5))
        url = reverse("admin:auth_group_add")
        self.assertEqual(
            self.client.post(url, {"name": "new"}).url, self.confirm
        )
        self.assertFalse(Group.objects.exists())
        self.client.post(self.confirm, {"code": self.codes.pop()})
        self.row.refresh_from_db()
        when = self.row.confirmed_at
        self.client.post(url, {"name": "new"})
        self.assertTrue(Group.objects.filter(name="new").exists())
        self.row.refresh_from_db()
        self.assertEqual(when, self.row.confirmed_at)

    def test_user_change_and_bulk_delete(self):
        self.client.get(self.admin)
        self.change(confirmed_at=timezone.now() - timedelta(minutes=6))
        other = User.objects.create_user("plain")
        url = reverse("admin:auth_user_change", args=[other.pk])
        data = {
            "username": "plain",
            "is_staff": "on",
            "is_active": "on",
            "date_joined_0": "2025-01-01",
            "date_joined_1": "12:00:00",
        }
        page = self.client.get(url)
        for group in page.context["inline_admin_formsets"]:
            prefix = group.formset.prefix
            data[prefix + "-TOTAL_FORMS"] = "0"
            data[prefix + "-INITIAL_FORMS"] = "0"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.confirm)
        other.refresh_from_db()
        self.assertFalse(other.is_staff)
        action = {
            "action": "delete_selected",
            "_selected_action": other.pk,
            "post": "yes",
        }
        result = self.client.post(
            reverse("admin:auth_user_changelist"), action
        )
        self.assertEqual(result.url, self.confirm)
        self.assertTrue(User.objects.filter(pk=other.pk).exists())

    def test_owner_email_and_ordinary_edit(self):
        self.client.get(self.admin)
        self.change(confirmed_at=timezone.now() - timedelta(minutes=6))
        url = reverse("admin:auth_user_change", args=[self.user.pk])
        page = self.client.get(url)
        data = {
            "username": self.user.username,
            "email": "new@example.invalid",
            "is_active": "on",
            "is_staff": "on",
            "is_superuser": "on",
            "date_joined_0": "2025-01-01",
            "date_joined_1": "12:00:00",
        }
        for group in page.context["inline_admin_formsets"]:
            prefix = group.formset.prefix
            data[prefix + "-TOTAL_FORMS"] = "0"
            data[prefix + "-INITIAL_FORMS"] = "0"
        self.assertEqual(self.client.post(url, data).url, self.confirm)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "owner@example.invalid")
        data.update(email=self.user.email, first_name="New")
        self.client.post(url, data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "New")

    def test_activity_and_device_label(self):
        stamp = timezone.now() - timedelta(minutes=2)
        self.change(last_seen_at=stamp, user_agent="<script>bad()</script>")
        page = self.client.get(self.security, REMOTE_ADDR="192.0.2.11")
        self.assertContains(page, "Неизвестный браузер")
        self.assertNotContains(page, "<script>bad()")
        self.assertContains(page, "192.0.2.11")
        self.row.refresh_from_db()
        last = self.row.last_seen_at
        self.client.get(self.security, REMOTE_ADDR="192.0.2.12")
        self.row.refresh_from_db()
        self.assertEqual(self.row.last_seen_at, last)
        self.assertEqual(self.client.get(self.admin).status_code, 200)

    def test_devices_and_stale_write(self):
        other = self.other()
        row = StaffSession.objects.get(pk=other.session["staff_id"])
        self.assertEqual(row.method, "recovery")
        stale = SessionStore(other.session.session_key)
        stale["test"] = True
        url = reverse("revoke_session", args=[row.pk])
        self.assertContains(self.client.get(self.security), url)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(self.client.post(url).status_code, 302)
        stale.save()
        self.assertEqual(other.get(self.security).status_code, 302)
        self.assertNotIn("_auth_user_id", other.session)
        self.assertEqual(self.client.get(self.security).status_code, 200)

    def test_ownership_and_csrf(self):
        other = self.other()
        pk = other.session["staff_id"]
        url = reverse("revoke_session", args=[pk])
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = self.client.cookies
        for path in (
            url,
            reverse("revoke_others"),
            reverse("extend_admin"),
            reverse("close_admin"),
            self.confirm,
        ):
            self.assertEqual(strict.post(path).status_code, 403)
        stranger = User.objects.create_user("stranger")
        StaffSession.objects.filter(pk=pk).update(user=stranger)
        for ident in (pk, uuid4(), self.row.pk):
            url = reverse("revoke_session", args=[ident])
            self.assertEqual(self.client.post(url).status_code, 404)
        self.assertFalse(
            StaffSession.objects.exclude(revoked_at=None).exists()
        )

    def test_revoke_others(self):
        browsers = [self.other(), self.other()]
        url = reverse("revoke_others")
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(
            self.client.post(url, {"code": self.codes.pop()}).status_code, 302
        )
        for other in browsers:
            self.assertEqual(other.get(self.security).status_code, 302)
        self.assertEqual(self.client.get(self.security).status_code, 200)
        self.assertEqual(
            StaffSession.objects.filter(revoked_at=None).count(), 1
        )
