from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons.leaves import balance, transfer
from cartoons.models import Cartoon, Medal, UserPreference


class MedalTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user("artist")
        self.giver = User.objects.create_user("reader")
        self.item = Cartoon.objects.create(title="Мульт", author=self.author)
        self.url = reverse("give_medal", args=[self.item.pk])
        self.client.force_login(self.giver)

    def test_paid(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.post(self.url, {"price": 1000})
        self.assertFalse(Medal.objects.exists())
        transfer(self.giver, 2000, "award", "Приз")
        for cost in (0, 1000, 1000):
            self.client.post(self.url, {"price": cost})
        self.assertEqual(balance(self.giver), 1000)
        medal = Medal.objects.get()
        url = reverse("redeem_medal", args=[self.item.pk, medal.pk])
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.author)
        self.client.post(url)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(balance(self.author), 1000)
        self.client.post(self.url, {"price": 1000})
        self.assertFalse(Medal.objects.exists())
        self.client.force_login(self.giver)
        self.client.post(self.url, {"price": 1000})
        self.assertEqual(balance(self.giver), 0)

    def test_fan(self):
        UserPreference.objects.update_or_create(
            user=self.giver,
            defaults={
                "fan_manual_until": timezone.localdate() + timedelta(days=3),
            },
        )
        transfer(self.giver, 1000, "award", "Приз")
        self.client.post(self.url, {"price": 0})
        self.client.force_login(self.author)
        self.client.post(reverse("redeem_medal", args=[
            self.item.pk, Medal.objects.get().pk,
        ]))
        self.assertEqual(balance(self.author), 1000)
        self.client.force_login(self.giver)
        self.client.post(self.url, {"price": 0})
        self.assertFalse(Medal.objects.exists())
        self.assertEqual(balance(self.giver), 1000)
        self.client.post(self.url, {"price": 1000})
        self.assertEqual(balance(self.giver), 0)
        other = Cartoon.objects.create(title="Другой")
        tomorrow = timezone.now() + timedelta(days=1)
        with patch("cartoons.medals.timezone.now", return_value=tomorrow):
            self.client.post(reverse("give_medal", args=[other.pk]),
                             {"price": 0})
        self.assertTrue(other.medals.exists())

    def test_cards(self):
        for i in range(6):
            Medal.objects.create(
                cartoon=self.item, giver=User.objects.create_user(f"user{i}"),
            )
        for compact in (True, False):
            html = render_to_string("cartoons/cartoon_card.html", {
                "cartoon": self.item, "compact": compact,
            })
            self.assertEqual(html.count("medal.png"), 5)
        page = self.client.get(reverse("detail", args=[self.item.pk]))
        self.assertContains(page, "Все медали (6)")
        self.assertContains(page, "Медаль от user5")
        self.assertContains(page, "Наградить")
