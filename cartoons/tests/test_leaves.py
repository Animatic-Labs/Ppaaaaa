import os
import uuid
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons import leaves
from cartoons.models import LeafOrder


class LeavesTests(TestCase):
    def setUp(self):
        self.artist = User.objects.create_user("artist")
        self.client.force_login(self.artist)
        self.url = "/leaves/treasury/"

    def test_history_profile_links(self):
        admin = User.objects.create_superuser("treasurer")
        self.client.force_login(admin)
        for action, name in (("issue", ""), ("award", "artist")):
            self.client.post(self.url, {
                "amount": 100, "action": action, "recipient": name,
                "reason": "Конкурс", "key": uuid.uuid4(),
            })
        admin.username = "renamed"
        admin.save()
        self.client.force_login(self.artist)
        for path, count in ((self.url, 2), ("/leaves/", 1)):
            page = self.client.get(path)
            url = reverse("user_profile", args=[admin.username])
            self.assertContains(
                page, f'<a href="{url}">treasurer</a>', count=count)
            url = reverse("user_profile", args=[self.artist.username])
            self.assertContains(page, f'<a href="{url}">artist</a>')
        admin.delete()
        User.objects.create_user("treasurer")
        url = reverse("user_profile", args=["treasurer"])
        for path in (self.url, "/leaves/"):
            page = self.client.get(path)
            self.assertContains(page, "treasurer")
            self.assertNotContains(page, f'href="{url}"')

    def test_treasury(self):
        data = dict(
            amount=5000,
            reason="Приз",
            action="award",
            recipient="artist",
            key=uuid.uuid4(),
        )
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.client.force_login(User.objects.create_superuser("root"))
        self.client.post(self.url, data)
        self.client.post(self.url, data)
        self.assertEqual(leaves.balance(self.artist), 5000)
        self.assertEqual(self.client.get(self.url).context["cash"], -5000)
        self.assertContains(
            self.client.get(self.url),
            '<strong class="text-danger-emphasis">-5000</strong>',
        )
        self.client.force_login(self.artist)
        self.assertContains(
            self.client.get("/leaves/"),
            '<strong class="text-success-emphasis">+5000</strong>',
        )
        self.client.force_login(User.objects.get(username="root"))
        data.update(key=uuid.uuid4(), amount=-5001)
        self.client.post(self.url, data)
        self.assertEqual(leaves.balance(self.artist), 5000)
        data.update(key=uuid.uuid4(), amount=-100)
        self.client.post(self.url, data)
        self.assertContains(self.client.get(self.url), "+100")
        data.update(key=uuid.uuid4(), recipient="", action="issue")
        self.client.post(self.url, data)
        self.assertEqual(self.client.get(self.url).context["cash"], -5000)
        self.assertEqual(leaves.balance(self.artist), 4900)
        leaves.transfer(self.artist, 1, "refund", "Личное")
        self.assertNotContains(self.client.get("/leaves/"), "Личное")
        self.client.logout()
        self.assertNotContains(self.client.get(self.url), "Личное")
        self.assertNotContains(
            self.client.get("/"), 'href="/leaves/treasury/"'
        )
        self.assertEqual(self.client.get("/leaves/").status_code, 302)

    @patch.dict(os.environ, LEAF_PAY="test", LEAF_SHOP="shop",
                LEAF_SECRET="secret", LEAF_RETURN="https://example.org/")
    @patch("cartoons.leaves.payment_api")
    def test_payment(self, api):
        self.assertEqual(self.client.post(
            "/leaves/buy/").status_code, 403)
        self.artist.is_superuser = True
        self.artist.save()
        self.client.get("/leaves/buy/")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.force_login(self.artist)
        data = dict(key=uuid.uuid4(), amount=999)
        self.assertEqual(self.client.post(
            "/leaves/buy/", data).status_code, 400)
        data.update(amount=1001)
        payment = str(uuid.uuid4())
        api.return_value = {
            "id": payment,
            "confirmation": {"confirmation_url": "https://example.org/"},
        }
        self.client.post("/leaves/buy/", data)
        self.client.post("/leaves/buy/", data)
        self.assertEqual(api.call_count, 1)
        order = LeafOrder.objects.get()
        self.assertEqual(
            api.call_args.kwargs["json"]["confirmation"]["return_url"],
            f"https://example.org/?order={order.pk}",
        )
        api.return_value = {
            "status": "succeeded", "paid": True, "id": payment,
            "metadata": {"order": str(order.pk)}, "test": True,
            "recipient": {"account_id": "shop"},
            "amount": {"currency": "RUB", "value": "10.00"},
        }
        leaves.check_order(order)
        self.assertEqual(leaves.balance(self.artist), 0)
        api.return_value["amount"]["value"] = "10.01"
        api.return_value["refunded_amount"] = {"value": "1.00"}
        leaves.check_order(order)
        self.assertEqual(leaves.balance(self.artist), 0)
        api.return_value.pop("refunded_amount")
        leaves.check_order(order)
        leaves.check_order(order)
        self.assertEqual(leaves.balance(self.artist), 1001)
