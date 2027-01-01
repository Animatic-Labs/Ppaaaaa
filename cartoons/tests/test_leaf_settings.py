import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from cartoons import leaves


class LeafSettingsTests(TestCase):
    def test_manual_fan(self):
        self.client.force_login(User.objects.create_user("fan"))
        page = self.client.get(reverse("wallet"))
        self.assertContains(page, "администратору на Бусти")
        self.assertNotContains(page, "Discord")
        self.assertEqual(self.client.post("/leaves/connect/").status_code, 404)
        self.assertEqual(self.client.get("/leaves/callback/").status_code, 404)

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
