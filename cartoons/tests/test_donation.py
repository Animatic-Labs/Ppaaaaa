from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons.models import UserPreference


class DonationTests(TestCase):
    marker = 'id="donation"'

    def setUp(self):
        self.user = User.objects.create_user("reader")
        self.url = reverse("dismiss_donation")

    def test_visibility(self):
        self.assertNotContains(self.client.get("/"), self.marker)
        self.client.force_login(self.user)
        self.assertContains(self.client.get("/"), self.marker)
        editor = self.client.get(reverse("editor_create"))
        self.assertNotContains(editor, self.marker)
        pref, _ = UserPreference.objects.get_or_create(user=self.user)
        pref.fan_manual_until = timezone.localdate()
        pref.save()
        self.assertNotContains(self.client.get("/"), self.marker)
        pref.fan_manual_until -= timedelta(days=1)
        pref.save()
        self.assertContains(self.client.get("/"), self.marker)

    def test_account_and_deadline(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertTrue(self.client.post(self.url).json()["dismissed"])
        other = Client()
        other.force_login(self.user)
        self.assertNotContains(other.get("/"), self.marker)
        pref = UserPreference.objects.get(user=self.user)
        end = pref.donation_dismissed_at + timedelta(days=30)
        with patch("django.utils.timezone.now") as now:
            now.return_value = end - timedelta(seconds=1)
            self.assertTrue(pref.donation_hidden)
            now.return_value = end
            self.assertFalse(pref.donation_hidden)

    def test_staff(self):
        self.user.is_staff = True
        for admin in (False, True):
            self.user.is_superuser = admin
            self.user.save()
            self.client.force_login(self.user)
            self.assertContains(self.client.get("/"), self.marker)

    def test_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url).status_code, 403)
