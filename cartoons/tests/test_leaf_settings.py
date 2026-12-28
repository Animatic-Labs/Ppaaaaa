import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from cartoons import leaves


class LeafSettingsTests(TestCase):
    @override_settings(
        LEAF_CLIENT="123", LEAF_CLIENT_SECRET="secret",
        LEAF_BOT_TOKEN="token", LEAF_GUILD="456", LEAF_ROLES="789",
        LEAF_CALLBACK="https://ppaaaaa.ru/leaves/callback/",
    )
    @patch.dict(os.environ, {}, clear=True)
    def test_wallet_connect(self):
        self.client.force_login(User.objects.create_user("fan"))
        page = self.client.get(reverse("wallet"))
        self.assertContains(page, "Привязать Discord")
        self.assertContains(page, "Привязывать Discord необязательно")
        self.assertContains(page, "администратору на Бусти")
        response = self.client.post(reverse("leaf_connect"))
        self.assertIn("client_id=123", response.url)
        with self.settings(LEAF_BOT_TOKEN=""):
            self.assertFalse(leaves.discord_ready())

    @override_settings(
        LEAF_PROVIDER="robokassa", LEAF_PAY="test",
        LEAF_ROBO_LOGIN="shop", LEAF_ROBO_PASS1="one",
        LEAF_ROBO_PASS2="two",
    )
    @patch.dict(os.environ, LEAF_PROVIDER="yookassa", LEAF_PAY="live")
    def test_shop_priority(self):
        self.assertTrue(leaves.payments())
        with self.settings(LEAF_PAY=""):
            self.assertFalse(leaves.payments())
