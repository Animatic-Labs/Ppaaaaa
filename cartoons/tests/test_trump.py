import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from cartoons import leaves, trump
from cartoons.models import Cartoon, LeafEntry, TrumpBid


@override_settings(RATE_LIMIT_ENABLED=False)
class TrumpTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
        clock = patch("cartoons.trump.timezone.now", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.buyer = User.objects.create_user("secret-buyer")
        self.other = User.objects.create_user("secret-other")
        self.artist = User.objects.create_user("artist")
        self.staff = User.objects.create_user("moderator", is_staff=True)
        self.first = Cartoon.objects.create(
            title="Кот", author=self.artist, tags=["кот"],
        )
        self.now += timedelta(seconds=1)
        self.second = Cartoon.objects.create(
            title="Другой кот", author=self.artist, tags=["кот", "пёс"],
        )
        for user in [self.buyer, self.other]:
            leaves.transfer(user, 1000, "award", "Тест")
        self.client.force_login(self.buyer)
        self.url = reverse("trump_place")

    def bid(self, buyer=None, cartoon=None, amount=10, key=None):
        return trump.purchase(
            buyer or self.buyer, (cartoon or self.first).pk,
            amount, key or uuid.uuid4(),
        )

    def test_purchase_repeat_and_no_refund(self):
        key = uuid.uuid4()
        first = self.bid(key=key)
        self.assertEqual(self.bid(key=key), first)
        self.assertEqual(leaves.balance(self.buyer), 990)
        with self.assertRaises(trump.BidError):
            self.bid(self.other, self.second, 10)
        second = self.bid(self.other, self.second, 11)
        self.assertEqual(trump.active(), second)
        self.assertEqual(leaves.balance(self.buyer), 990)
        self.assertEqual(leaves.balance(self.other), 989)
        self.assertEqual(TrumpBid.objects.count(), 2)
        self.assertEqual(
            LeafEntry.objects.filter(kind="trump").count(), 2,
        )
        with self.assertRaises(trump.BidError):
            self.bid(self.other, self.second, 1001)
        self.assertEqual(trump.active(), second)

    def test_moderation_restores_only_remaining_time(self):
        first = self.bid()
        self.now += timedelta(hours=3)
        second = self.bid(self.other, self.second, 20)
        url = reverse("trump_remove", args=[second.pk])
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(trump.active(), first)
        self.assertEqual(trump.active().expires_at, first.expires_at)
        self.assertEqual(leaves.balance(self.other), 980)
        self.client.post(url)
        self.assertEqual(trump.active(), first)
        self.now = first.expires_at
        self.assertIsNone(trump.active())
        self.assertEqual(trump.minimum(trump.active()), 1)

    def test_skip_same_cartoon_and_deleted_cartoon(self):
        first = self.bid()
        second = self.bid(self.other, self.second, 20)
        third = self.bid(self.buyer, self.second, 30)
        trump.remove(self.staff, third.pk)
        self.assertEqual(trump.active(), first)
        second.refresh_from_db()
        self.assertIsNotNone(second.removed_at)
        self.first.delete()
        self.assertIsNone(trump.active())
        self.assertEqual(TrumpBid.objects.count(), 3)

    def test_no_restoration_after_expiry(self):
        first = self.bid()
        self.now += timedelta(hours=2)
        second = self.bid(self.other, self.second, 20)
        self.now = first.expires_at
        trump.remove(self.staff, second.pk)
        self.assertIsNone(trump.active())
        self.assertEqual(self.bid(amount=1).previous_id, None)

    def test_search_and_index_priority(self):
        self.bid()
        for sort in ("new", "popular", "trending", "trending_24h"):
            response = self.client.get(reverse("index"), {"sort": sort})
            self.assertEqual(response.context["cartoons"][0], self.first)
            self.assertContains(response, 'class="trump-card-link"')
            self.assertContains(response, "shadow-sm trump-card")
        response = self.client.get(reverse("search"), {"q": "кот"})
        self.assertEqual(response.context["cartoons"][0], self.first)
        response = self.client.get(reverse("search"), {"tag": "пёс"})
        self.assertEqual(list(response.context["cartoons"]), [self.second])
        response = self.client.get(reverse("search"), {
            "q": "кот", "extag": "кот",
        })
        self.assertEqual(list(response.context["cartoons"]), [])
        response = self.client.get(reverse("search"), {
            "q": "кот", "ajax": "1",
        })
        self.assertIn("trump-card-link", response.json()["results_html"])
        self.now += timedelta(hours=12)
        response = self.client.get(reverse("index"), {"sort": "new"})
        self.assertEqual(response.context["cartoons"][0], self.second)

    def test_anonymity_and_staff_identity(self):
        self.bid()
        self.client.force_login(self.other)
        response = self.client.get(self.url)
        self.assertNotContains(response, self.buyer.username)
        self.assertContains(response, self.first.title)
        self.assertNotContains(Client().get(self.url), self.buyer.username)
        treasury = Client().get(reverse("treasury"))
        self.assertNotContains(treasury, self.buyer.username)
        self.assertContains(treasury, "Оплата козырного места")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.url), self.buyer.username)

    def test_form_prefill_and_invalid_submission(self):
        response = self.client.get(self.url, {"cartoon": self.second.pk})
        self.assertContains(response, reverse("detail", args=[self.second.pk]))
        self.assertEqual(
            response.context["form"].initial["cartoon"],
            reverse("detail", args=[self.second.pk]),
        )
        data = {"amount": 10, "cartoon": "/cartoon/99999/",
                "key": uuid.uuid4()}
        self.assertContains(
            self.client.post(self.url, data), "Мульт не найден",
        )
        data["cartoon"] = "https://example.org/cartoon/1/"
        self.assertContains(self.client.post(self.url, data), "на этом сайте")
        data["cartoon"] = reverse("detail", args=[self.first.pk])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(TrumpBid.objects.count(), 1)
        self.assertEqual(leaves.balance(self.buyer), 990)
        self.assertContains(Client().get(self.url), "Войти, чтобы купить")
        self.assertEqual(Client().post(self.url, data).status_code, 302)

    def test_history_pagination_and_no_duplicate_feed(self):
        for amount in range(1, 22):
            self.bid(amount=amount)
        for number in range(13):
            Cartoon.objects.create(title=f"Мульт {number}")
        response = self.client.get(self.url, {"page": 2})
        self.assertEqual(len(response.context["page"]), 1)
        first = self.client.get(reverse("index"), {"sort": "new"})
        second = self.client.get(reverse("index"), {"page": 2})
        ids = [c.pk for c in first.context["cartoons"]]
        ids += [c.pk for c in second.context["cartoons"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[0], self.first.pk)

    def test_atomic_rollback_and_csrf(self):
        with patch("cartoons.trump.TrumpBid.objects.create",
                   side_effect=RuntimeError("Запись не сохранена")):
            with self.assertRaises(RuntimeError):
                self.bid()
        self.assertEqual(leaves.balance(self.buyer), 1000)
        self.assertFalse(LeafEntry.objects.filter(kind="trump").exists())
        self.assertIsNone(trump.active())
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.buyer)
        response = client.post(self.url, {
            "cartoon": self.first.pk, "amount": 10, "key": uuid.uuid4(),
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TrumpBid.objects.exists())
