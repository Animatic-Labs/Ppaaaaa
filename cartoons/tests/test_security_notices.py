import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Event
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.db import connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cartoons.models import SecurityEvent, SecurityNotice
from cartoons.security_cleanup import cleanup, maintain
from cartoons.security_events import notify, record
from cartoons.security_notices import alert, deliver, enqueue, process


@override_settings(
    STAFF_2FA_REQUIRED=False,
    SITE_URL="https://example.invalid",
    ADMIN_EMAIL="alerts@example.invalid",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class NoticeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "test",
            password="test",
            email="user@example.invalid",
            is_staff=True,
        )

    def test_smtp_failure_does_not_close_admin(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        with patch("cartoons.security_notices.send", side_effect=OSError):
            with self.captureOnCommitCallbacks(execute=True):
                for _ in range(2):
                    page = self.client.get(reverse("admin:index"))
                    self.assertEqual(page.status_code, 200)
        notice = SecurityNotice.objects.get(kind="admin_open")
        self.assertEqual(notice.status, "pending")
        self.assertEqual(notice.attempts, 1)

    def test_password_change_signal(self):
        self.client.force_login(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("password_change"), {
                "old_password": "test",
                "new_password1": "Unrelated-test-longpass-1958!",
                "new_password2": "Unrelated-test-longpass-1958!",
            })
        self.assertEqual(response.status_code, 302)
        event = SecurityEvent.objects.get(event_type="password")
        self.assertEqual(event.changes, {"password": True})
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("longpass", mail.outbox[0].body)

    def test_delivery_on_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                notify(self.user, "password")
                transaction.set_rollback(True)
        self.assertFalse(SecurityNotice.objects.exists())
        with self.captureOnCommitCallbacks(execute=True):
            event = notify(self.user, "password")
            enqueue(event, self.user.email, "account")
            notice = SecurityNotice.objects.get()
            self.assertNotIn(self.user.email, notice.destination)
            self.assertFalse(mail.outbox)
        self.assertEqual(len(mail.outbox), 1)
        notice.refresh_from_db()
        self.assertEqual(notice.status, "sent")
        self.assertFalse(notice.destination)
        self.assertFalse(deliver(notice.pk))
        self.assertIn(
            "https://example.invalid/settings/security/", mail.outbox[0].body
        )
        self.assertNotIn(reverse("admin:index"), mail.outbox[0].body)

    def test_retries_and_failure(self):
        notify(self.user, "factor_reset")
        now = timezone.now()
        with patch(
            "cartoons.security_notices.send", side_effect=OSError("private")
        ):
            for index, minutes in enumerate([5, 15, 60, 0], start=1):
                with patch("django.utils.timezone.now", return_value=now):
                    call_command("send_security_notices", stdout=StringIO())
                    item = SecurityNotice.objects.get()
                    self.assertEqual(item.attempts, index)
                    self.assertFalse(deliver(item.pk))
                    if minutes:
                        now += timedelta(minutes=minutes)
                        self.assertEqual(item.next_attempt_at, now)
            self.assertEqual(item.status, "failed")
            self.assertFalse(item.destination)
        self.assertFalse(mail.outbox)

    def test_recovery_after_smtp_error(self):
        with patch("cartoons.security_notices.send", side_effect=OSError):
            with self.captureOnCommitCallbacks(execute=True):
                notify(self.user, "admin_open")
        item = SecurityNotice.objects.get()
        self.assertEqual(item.status, "pending")
        with patch(
            "django.utils.timezone.now", return_value=item.next_attempt_at
        ):
            self.assertEqual(process(1), 1)
            self.assertEqual(process(1), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_alert_summary(self):
        for kind in ("locked", "distributed"):
            with self.captureOnCommitCallbacks(execute=True):
                alert(kind, self.user)
            with self.captureOnCommitCallbacks(execute=True):
                alert(kind, self.user)
                alert(kind, self.user)
            self.assertEqual(
                SecurityNotice.objects.filter(kind=kind).count(), 2
            )
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(process(10), 0)
        with patch(
            "django.utils.timezone.now",
            return_value=timezone.now() + timedelta(minutes=31),
        ):
            self.assertEqual(process(10), 2)
        self.assertEqual(len(mail.outbox), 4)
        self.assertIn("Событий - 2", mail.outbox[-1].body)

    def test_lifetime(self):
        notify(self.user, "codes")
        notice = SecurityNotice.objects.get()
        SecurityNotice.objects.update(
            created_at=timezone.now() - timedelta(days=1)
        )
        self.assertFalse(deliver(notice.pk))
        cleanup(10, dry_run=True)
        notice.refresh_from_db()
        self.assertTrue(notice.destination)
        cleanup(10)
        notice.refresh_from_db()
        self.assertFalse(notice.destination)
        SecurityNotice.objects.update(
            created_at=timezone.now() - timedelta(days=7)
        )
        cleanup(10)
        self.assertFalse(SecurityNotice.objects.exists())
        self.assertTrue(SecurityEvent.objects.exists())

    def test_fallback(self):
        notify(self.user, "codes")
        notify(self.user, "password")
        with patch("cartoons.security_cleanup._next", 0):
            with self.settings(SECURITY_CRON_ENABLED=True):
                maintain()
            self.assertFalse(mail.outbox)
            maintain()
            maintain()
        self.assertEqual(len(mail.outbox), 1)

    def test_email_confirmation(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        url = reverse("admin:auth_user_change", args=[self.user.pk])
        data = {
            "username": self.user.username,
            "is_staff": "on",
            "is_active": "on",
            "is_superuser": "on",
            "email": "new@example.invalid",
            "date_joined_0": "2025-01-01",
            "date_joined_1": "12:00:00",
        }
        for inline in self.client.get(url).context["inline_admin_formsets"]:
            for key in ["TOTAL_FORMS", "INITIAL_FORMS"]:
                data[inline.formset.prefix + "-" + key] = "0"
        response = self.client.post(url, data)
        check = reverse("verify_staff_email")
        self.assertEqual(response.url, check)
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r"[0-9]{8}", mail.outbox[0].body).group()
        self.client.post(check, {"password": "test", "code": "incorrect"})
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.email, data["email"])
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(check, {"password": "test", "code": code})
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, data["email"])
        self.assertEqual(
            {m.to[0] for m in mail.outbox[1:]},
            {"user@example.invalid", "new@example.invalid"},
        )
        self.assertEqual(len(mail.outbox), 3)
        self.client.post(check, {"password": "test", "code": code})
        self.assertEqual(
            SecurityEvent.objects.filter(event_type="email").count(), 1
        )
        for msg in mail.outbox[1:]:
            self.assertNotIn(code, msg.body)


class QueueWorkers(TransactionTestCase):
    def test_single_claim(self):
        event = record("admin_open")
        notice = enqueue(
            event,
            "user@example.invalid",
            "account",
            due=timezone.now() + timedelta(minutes=1),
        )
        SecurityNotice.objects.update(next_attempt_at=timezone.now())
        started, release = Event(), Event()

        def send(item):
            started.set()
            release.wait(10)

        def worker():
            try:
                return deliver(notice.pk)
            finally:
                connections.close_all()

        with patch(
            "cartoons.security_notices.send_notice", side_effect=send
        ) as mock:
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(worker)
                try:
                    self.assertTrue(started.wait(5))
                    self.assertFalse(deliver(notice.pk))
                finally:
                    release.set()
                self.assertTrue(task.result())
        self.assertEqual(mock.call_count, 1)
