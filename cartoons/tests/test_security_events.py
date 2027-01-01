import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cartoons.models import (
    AccountAccessLog,
    Cartoon,
    Comment,
    SecurityEvent,
    SecurityNotice,
    StaffSession,
    RateLimitEvent,
)
from cartoons.security_cleanup import cleanup
from cartoons.security_events import record


@override_settings(
    STAFF_2FA_REQUIRED=False,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class EventTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser(
            "owner", "owner@example.invalid", "test"
        )
        self.other = User.objects.create_user("other", is_staff=True)
        self.client.force_login(self.owner)

    def test_journal_permissions(self):
        event = record("login", self.owner)
        notice = SecurityNotice.objects.first()
        for model, item in [
            ("securityevent", event),
            ("securitynotice", notice),
        ]:
            name = "admin:cartoons_" + model
            url = reverse(name + "_changelist")
            detail = reverse(name + "_change", args=[item.pk])
            self.assertEqual(self.client.get(url).status_code, 200)
            page = self.client.get(detail)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, notice.destination)
            self.assertEqual(self.client.post(detail, {}).status_code, 403)
            for path in (
                reverse(name + "_add"),
                reverse(name + "_delete", args=[item.pk]),
            ):
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path, {}).status_code, 403)
            self.client.post(
                url,
                {
                    "action": "delete_selected",
                    "_selected_action": item.pk,
                    "post": "yes",
                },
            )
            self.assertTrue(type(item).objects.filter(pk=item.pk).exists())
            self.client.force_login(self.other)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.get(detail).status_code, 403)
            self.client.force_login(self.owner)
        self.assertTrue(
            SecurityEvent.objects.filter(event_type="denied").exists()
        )

    def test_logged_change(self):
        result = self.client.post(
            reverse("admin:auth_group_add"), {"name": "editors"}
        )
        self.assertEqual(result.status_code, 302)
        entry = LogEntry.objects.get()
        event = SecurityEvent.objects.get(log_entry_id=entry.pk)
        self.assertEqual(event.actor_id, self.owner.pk)
        self.assertEqual(event.target_id, Group.objects.get().pk)
        self.assertEqual(event.category, "admin")
        page = self.client.get(
            reverse("admin:cartoons_securityevent_changelist"),
            {
                "event_type__exact": "admin_change",
                "actor_id__exact": self.owner.pk,
            },
        )
        self.assertEqual(page.context["cl"].result_count, 1)

    def test_delete_rollback_and_private_fields(self):
        item = Cartoon.objects.create(author=self.owner)
        comment = Comment.objects.create(
            cartoon=item, author=self.owner, text="private-note"
        )
        url = reverse("delete_own_comment", args=[comment.pk])
        with patch("cartoons.views.record_security", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(url)
        comment.refresh_from_db()
        self.assertFalse(comment.is_deleted)
        self.client.post(url, {"password": "sensitive", "code": "888888"})
        event = SecurityEvent.objects.get(event_type="comment_deleted")
        self.assertEqual(event.target_id, comment.pk)
        self.assertNotIn("private-note", str(event.__dict__))
        self.assertNotIn("888888", str(event.__dict__))
        self.assertNotIn("sensitive", str(event.__dict__))
        with self.assertRaises(ValueError):
            record("password=secret")
        item = record(
            "settings", changes={"payload": "secret", "email": "a@example.net"}
        )
        self.assertEqual(item.changes, {"email": True})

    def test_mute_and_comment_share_request(self):
        user = User.objects.create_user("member")
        item = Cartoon.objects.create(author=user)
        comment = Comment.objects.create(
            cartoon=item, author=user, text="text"
        )
        data = {"reason": "Спам", "duration": 1, "unit": 1}
        self.client.post(reverse("mute_comment", args=[comment.pk]), data)
        mute = SecurityEvent.objects.get(event_type="mute")
        self.assertTrue(
            SecurityEvent.objects.filter(
                request_id=mute.request_id, event_type="comment_deleted"
            ).exists()
        )
        self.assertNotIn("Спам", json.dumps(mute.changes, ensure_ascii=False))
        url = reverse("mute", args=[user.pk])
        self.client.post(url, data)
        self.client.post(url, {"action": "remove"})
        for kind in ("mute_changed", "unmute"):
            self.assertEqual(
                SecurityEvent.objects.filter(event_type=kind).count(), 1
            )

    def test_failure_window_and_history(self):
        now = timezone.now()
        with patch("django.utils.timezone.now", return_value=now):
            for _ in range(5):
                event = record("login_failed", self.other)
        self.assertEqual(event.count, 5)
        self.assertEqual(event.last_at, now)
        with transaction.atomic():
            record("settings", pk=123)
            transaction.set_rollback(True)
        self.assertFalse(SecurityEvent.objects.filter(target_id=123).exists())
        self.other.delete()
        self.assertTrue(SecurityEvent.objects.filter(pk=event.pk).exists())

    def test_cleanup(self):
        self.client.post(reverse("admin:auth_group_add"), {"name": "keepers"})
        logs = LogEntry.objects.count()
        access = AccountAccessLog.objects.count()
        now = timezone.now()
        day = timedelta(days=1)
        for kind, age in [("login", 90), ("settings", 180)]:
            for stamp in [
                now - day * age,
                now - day * age + timedelta(seconds=1),
            ]:
                event = record(kind, pk=123)
                SecurityEvent.objects.filter(pk=event.pk).update(
                    last_at=stamp, occurred_at=stamp
                )
        for expiry in [now - 8 * day, now + day]:
            StaffSession.objects.create(
                user=self.owner,
                last_seen_at=now,
                verified_at=now,
                expires_at=expiry,
                method="totp",
                factor_revision="x",
            )
        RateLimitEvent.objects.create(key="login-ip:old", created_at=now - day)
        RateLimitEvent.objects.create(key="login-ip:recent")
        RateLimitEvent.objects.create(key="other", created_at=now - day)
        with patch("django.utils.timezone.now", return_value=now):
            report = StringIO()
            call_command("cleanup_security_data", dry_run=True, stdout=report)
            self.assertIn("'admin': 1", report.getvalue())
            self.assertEqual(
                SecurityEvent.objects.filter(target_id=123).count(), 4
            )
            cleanup(1)
            cleanup(1)
        self.assertEqual(
            SecurityEvent.objects.filter(target_id=123).count(), 2
        )
        self.assertEqual(StaffSession.objects.count(), 1)
        self.assertEqual(
            RateLimitEvent.objects.filter(key__startswith="login-ip:").count(),
            1,
        )
        self.assertTrue(RateLimitEvent.objects.filter(key="other").exists())
        self.assertEqual(LogEntry.objects.count(), logs)
        self.assertEqual(AccountAccessLog.objects.count(), access)
