import hashlib
import os
import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons.leaves import balance, payments
from cartoons.models import LeafEntry, LeafOrder


@patch.dict(os.environ, LEAF_PROVIDER="robokassa", LEAF_PAY="test",
            LEAF_ROBO_LOGIN="shop", LEAF_ROBO_PASS1="first",
            LEAF_ROBO_PASS2="second")
class RoboTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("test", is_superuser=True)
        self.client.force_login(self.user)
        self.params = {"key": str(uuid.uuid4()), "amount": 1000}
        self.result = "/leaves/robokassa/result/"
        self.success = "/leaves/robokassa/success/"

    def checkout(self):
        response = self.client.post(reverse("leaf_buy"), self.params)
        url = urlsplit(response.url)
        self.assertEqual(url.hostname, "auth.robokassa.ru")
        fields = parse_qs(url.query)
        self.assertEqual(fields["IsTest"], ["1"])
        self.assertEqual(fields["OutSum"], ["10.00"])
        self.invoice = fields["InvId"][0]
        raw = f"shop:10.00:{self.invoice}:first"
        self.assertEqual(fields["SignatureValue"],
                         [hashlib.sha256(raw.encode()).hexdigest()])

    def notice(self, password="second", amount="10.000000"):
        raw = f"{amount}:{self.invoice}:{password}"
        return {"InvId": self.invoice, "OutSum": amount,
                "SignatureValue": hashlib.sha256(raw.encode()).hexdigest()}

    def test_once(self):
        self.checkout()
        self.client.post(reverse("leaf_buy"), self.params)
        self.assertEqual(LeafOrder.objects.count(), 1)
        for send in (self.client.post, self.client.get):
            response = send(self.result, self.notice())
            self.assertEqual(response.content, ("OK" + self.invoice).encode())
        self.client.get(self.success, self.notice("first"))
        self.assertEqual(LeafEntry.objects.count(), 1)
        self.assertEqual(balance(self.user), 1000)

    def test_return(self):
        self.checkout()
        self.client.get("/leaves/robokassa/fail/")
        self.assertEqual(balance(self.user), 0)
        self.client.get(self.success, self.notice("first"))
        self.assertEqual(balance(self.user), 1000)
        self.client.post(self.result, self.notice())
        self.assertEqual(balance(self.user), 1000)

    def test_invalid(self):
        self.checkout()
        for data in (self.notice("first"), self.notice(amount="9"),
                     self.notice() | {"Shp_x": "1"}, {}):
            self.assertEqual(self.client.post(
                self.result, data).status_code, 400)
        self.client.force_login(User.objects.create_user(
            "other", is_superuser=True))
        self.assertEqual(self.client.get(
            self.success, self.notice("first")).status_code, 403)
        with patch.dict(os.environ, LEAF_PAY="live"):
            self.assertFalse(payments())
            self.client.post(self.result, self.notice())
        self.assertEqual(balance(self.user), 0)

    def test_restricted(self):
        self.client.force_login(User.objects.create_user("ordinary"))
        self.assertEqual(self.client.post(
            reverse("leaf_buy"), self.params).status_code, 403)
