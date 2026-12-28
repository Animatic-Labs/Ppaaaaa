import os
import uuid
from unittest.mock import patch

import requests
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from cartoons.leaves import balance
from cartoons.models import LeafEntry, LeafOrder


@patch.dict(os.environ, LEAF_SHOP="shop", LEAF_SECRET="dummy",
            LEAF_PAY="test", LEAF_RETURN="https://example.org/leaves/")
class PaymentChecks(TestCase):
    def setUp(self):
        self.buyer = User.objects.create_user("buyer")
        self.client.force_login(self.buyer)
        self.order = LeafOrder.objects.create(
            owner=self.buyer, amount=1000, state="pending",
            payment=str(uuid.uuid4()),
        )
        self.result = {
            "id": self.order.payment, "paid": True, "status": "succeeded",
            "test": True, "recipient": {"account_id": "shop"},
            "metadata": {"order": str(self.order.pk)},
            "amount": {"currency": "RUB", "value": "10.00"},
        }
        self.api = self.enterContext(patch(
            "cartoons.leaves.payment_api", return_value=self.result))
        self.url = reverse("leaf_notification")
        self.back = reverse("wallet") + "?order=" + str(self.order.pk)
        self.payload = {
            "type": "notification", "event": "payment.succeeded",
            "object": {"id": self.order.payment, "paid": True},
        }

    def notify(self):
        return Client(enforce_csrf_checks=True).post(
            self.url, self.payload, content_type="application/json")

    def verify_once(self):
        self.assertEqual(self.notify().status_code, 200)
        self.client.get(self.back)
        call_command("sync_leaves", "--payments-only")
        self.assertEqual(balance(self.buyer), 1000)
        self.assertEqual(LeafEntry.objects.count(), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, "paid")

    def test_notice_first(self):
        self.assertEqual(self.notify().status_code, 200)
        self.api.assert_called_once_with("GET", "/" + self.order.payment)
        self.verify_once()
        self.assertEqual(self.api.call_count, 1)

    def test_return_first(self):
        page = self.client.get(self.back, follow=True)
        self.assertContains(page, "Начислено 1000 листиков")
        self.verify_once()

    def test_cron_first(self):
        call_command("sync_leaves", "--payments-only")
        self.assertEqual(balance(self.buyer), 1000)
        self.verify_once()

    def test_other_buyer(self):
        self.client.force_login(User.objects.create_user("other"))
        self.client.get(self.back)
        self.client.get(reverse("wallet") + "?order=bad")
        self.api.assert_not_called()

    def test_forged(self):
        self.result.update(status="pending", paid=False)
        self.assertEqual(self.notify().status_code, 503)
        self.assertEqual(balance(self.buyer), 0)
        self.result.update(status="succeeded", paid=True, test=False)
        self.client.get(self.back)
        self.assertEqual(balance(self.buyer), 0)

    def test_unavailable(self):
        self.api.side_effect = requests.Timeout()
        self.assertEqual(self.notify().status_code, 503)
        page = self.client.get(self.back, follow=True)
        self.assertContains(page, "Ждём подтверждения")
        self.assertEqual(balance(self.buyer), 0)
        self.api.side_effect = None
        call_command("sync_leaves", "--payments-only")
        self.verify_once()

    def test_canceled(self):
        self.payload["event"] = "payment.canceled"
        self.result.update(status="canceled", paid=False)
        self.assertEqual(self.notify().status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.state, "canceled")
        self.assertEqual(balance(self.buyer), 0)

    def test_invalid(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.client.post(
            self.url, "{}", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(
            self.url, "x" * 65537,
            content_type="application/json").status_code, 413)
        self.payload["object"]["id"] = str(uuid.uuid4())
        self.assertEqual(self.notify().status_code, 200)
        self.api.assert_not_called()
