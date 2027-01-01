import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from cartoons.models import Cartoon, Comment, Mute, SecondFactor


@override_settings(
    TOTP_KEY=Fernet.generate_key().decode(),
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class FactorTests(TestCase):
    def setUp(self):
        self.creds = {"username": "artist", "password": "test-password"}
        self.user = User.objects.create_superuser(
            **self.creds, email="a@example.org"
        )
        self.client.force_login(self.user)
        self.url = reverse("security")
        response = self.client.post(self.url, dict(self.creds, action="start"))
        secret = response.context["manual"]
        self.assertContains(response, "data:image/png")
        self.otp = pyotp.TOTP(secret)
        self.code = self.otp.now()
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(
                self.url, {"action": "confirm", "code": self.code}
            )
        self.codes = result.context["codes"]
        self.assertEqual(len(set(self.codes)), 10)
        self.assertEqual(len(mail.outbox), 1)
        factor = SecondFactor.objects.get()
        self.assertNotIn(secret, factor.secret)
        self.assertNotIn(self.codes[0], factor.recovery)

    def test_login_and_trust(self):
        client = Client()
        for url in (reverse("admin:login"), reverse("login")):
            response = client.post(url, self.creds)
            self.assertRedirects(response, reverse("second_step"))
            self.assertNotIn("_auth_user_id", client.session)
        verify = reverse("second_step")
        client.post(verify, {"code": self.code})
        self.assertNotIn("_auth_user_id", client.session)
        client.post(verify, {"code": self.codes[0], "trust": "on"})
        self.assertIn("_auth_user_id", client.session)
        client.post(reverse("logout"))
        client.post(reverse("login"), self.creds)
        self.assertIn("_auth_user_id", client.session)
        item = Cartoon.objects.create(author=self.user)
        url = reverse("delete_own_cartoon", args=[item.pk])
        self.assertEqual(client.post(url).status_code, 403)
        self.assertEqual(
            client.post(url, {"code": self.codes[0]}).status_code, 403
        )
        self.assertEqual(
            client.post(url, {"code": self.codes[1]}).status_code, 200
        )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                self.url, dict(self.creds, action="renew", code=self.codes[2])
            )
        self.assertEqual(len(mail.outbox), 3)
        self.assertIn("Использован резервный код", mail.outbox[1].subject)
        self.assertIn("Перевыпущены", mail.outbox[2].subject)
        client.post(reverse("logout"))
        client.post(reverse("login"), self.creds)
        self.assertNotIn("_auth_user_id", client.session)
        client.post(verify, {"code": self.codes[3]})
        self.assertNotIn("_auth_user_id", client.session)

    def test_mute_and_delete(self):
        other = User.objects.create(username="other")
        item = Cartoon.objects.create(author=other)
        comment = Comment.objects.create(author=other, cartoon=item)
        for route, pk in [
            ("delete_comment", comment.pk),
            ("delete_cartoon", item.pk),
        ]:
            url = reverse(route, args=[pk])
            self.assertEqual(self.client.post(url).status_code, 403)
        url = reverse("mute_comment", args=[comment.pk])
        data = {"reason": "Спам", "duration": 1, "unit": 1}
        self.assertContains(self.client.post(url, data), 'name="code"')
        self.assertFalse(Mute.objects.exists())
        self.client.post(url, dict(data, code=self.codes[0]))
        self.assertTrue(Mute.objects.exists())
        comment.refresh_from_db()
        self.assertTrue(comment.is_deleted)

    def test_lockout_and_admin_reset(self):
        data = dict(self.creds, action="disable")
        for _ in range(5):
            self.client.post(self.url, dict(data, code="wrong"))
        self.client.post(self.url, dict(data, code=self.codes[0]))
        self.assertTrue(SecondFactor.objects.exists())
        call_command("reset_2fa", self.user.pk, username=self.user.username)
        self.assertFalse(SecondFactor.objects.exists())

    def test_owner_recovery_rehearsal(self):
        admin = reverse("admin:index")
        verify = reverse("second_step")
        browser = Client()
        browser.post(reverse("admin:login"), self.creds)
        browser.post(verify, {"code": self.codes[0]})
        self.assertEqual(browser.get(admin).status_code, 200)

        other = Client()
        other.post(reverse("admin:login"), self.creds)
        other.post(verify, {"code": self.codes[0]})
        self.assertNotIn("_auth_user_id", other.session)
        with self.assertRaises(CommandError):
            call_command("reset_2fa", self.user.pk, username="wrong")
        self.assertTrue(SecondFactor.objects.filter(user=self.user).exists())
        self.assertEqual(browser.get(admin).status_code, 200)
        keys = [browser.session.session_key, self.client.session.session_key]
        unrelated = Client()
        unrelated.force_login(User.objects.create_user("other"))
        with self.captureOnCommitCallbacks(execute=True):
            call_command(
                "reset_2fa", self.user.pk, username=self.user.username
            )
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])
        self.assertFalse(SecondFactor.objects.exists())
        self.assertFalse(Session.objects.filter(pk__in=keys).exists())
        self.assertEqual(browser.get(admin).status_code, 302)
        self.assertNotIn("_auth_user_id", browser.session)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(unrelated.get(self.url).status_code, 200)

        owner = Client()
        owner.post(reverse("login"), self.creds)
        setup = owner.post(self.url, dict(self.creds, action="start"))
        otp = pyotp.TOTP(setup.context["manual"])
        result = owner.post(self.url, {"action": "confirm", "code": otp.now()})
        new_codes = result.context["codes"]
        self.assertNotIn(self.codes[1], new_codes)
        self.assertNotEqual(browser.get(admin).status_code, 200)
        fresh = Client()
        fresh.post(reverse("admin:login"), self.creds)
        fresh.post(verify, {"code": self.codes[1]})
        self.assertNotIn("_auth_user_id", fresh.session)
        fresh.post(verify, {"code": new_codes[0]})
        self.assertEqual(fresh.get(admin).status_code, 200)

    def test_disable(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                self.url,
                dict(self.creds, action="disable", code=self.codes[0]),
            )
        self.assertFalse(SecondFactor.objects.exists())
        self.assertEqual(len(mail.outbox), 3)
        self.assertIn("Использован резервный код", mail.outbox[1].subject)
        self.assertIn("Отключена", mail.outbox[2].subject)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_stale_verified_session_after_reset(self):
        # A concurrent request could save a verified session after the scan.
        SecondFactor.objects.filter(user=self.user).delete()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.cache")
    def test_reset_requires_supported_sessions(self):
        with self.assertRaises(CommandError):
            call_command(
                "reset_2fa", self.user.pk, username=self.user.username
            )
        self.assertTrue(SecondFactor.objects.filter(user=self.user).exists())

    def test_admin_delete(self):
        item = Cartoon.objects.create(author=self.user)
        url = reverse("admin:cartoons_cartoon_delete", args=[item.pk])
        self.assertContains(self.client.get(url), "Код 2FA")
        self.assertEqual(
            self.client.post(url, {"post": "yes"}).status_code, 403
        )
        self.client.post(url, {"post": "yes", "code": self.codes[0]})
        self.assertFalse(Cartoon.objects.exists())

    def test_next_totp_and_old_session(self):
        client = Client()
        client.force_login(self.user)
        self.assertEqual(client.get(self.url).status_code, 302)
        client.post(reverse("login"), self.creds)
        step = SecondFactor.objects.get().last_step + 1
        code = self.otp.generate_otp(step)
        client.post(reverse("second_step"), {"code": code})
        self.assertIn("_auth_user_id", client.session)
        item = Cartoon.objects.create(author=self.user)
        comment = Comment.objects.create(author=self.user, cartoon=item)
        url = reverse("delete_own_comment", args=[comment.pk])
        self.assertEqual(client.post(url, {"code": code}).status_code, 403)
        response = client.post(url, {"code": self.codes[0]})
        self.assertEqual(response.status_code, 200)
        comment.refresh_from_db()
        self.assertTrue(comment.is_deleted)

    def test_regular_mute_and_bulk_delete(self):
        target = User.objects.create(username="other")
        url = reverse("mute", args=[target.pk])
        data = {"reason": "Спам", "duration": 1, "unit": 1}
        self.client.post(url, data)
        self.assertFalse(Mute.objects.exists())
        self.client.post(url, dict(data, code=self.codes[0]))
        self.assertTrue(Mute.objects.exists())
        item = Cartoon.objects.create(author=self.user)
        url = reverse("admin:cartoons_cartoon_changelist")
        data = {"action": "delete_selected", "_selected_action": item.pk}
        self.assertContains(self.client.post(url, data), "Код 2FA")
        data["post"] = "yes"
        self.assertEqual(self.client.post(url, data).status_code, 403)
        self.client.post(url, dict(data, code=self.codes[1]))
        self.assertFalse(Cartoon.objects.exists())
