from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons import leaves, rewards, weekly
from cartoons.models import Cartoon, CartoonLike, Medal, WeeklyClock


class RewardsTests(TestCase):
    def setUp(self):
        self.sender = User.objects.create_user("artist")
        self.reader = User.objects.create_user("reader")
        self.client.force_login(self.sender)
        self.item = Cartoon.objects.create(author=self.sender, title="Лес")

    def test_gift(self):
        leaves.transfer(self.sender, 10, "award", "Приз")
        url = reverse("leaf_gift")
        page = self.client.get(reverse("wallet"), {"find": "read"})
        self.assertContains(page, "<option>reader</option>")
        for name, amount in [("artist", 1), ("reader", 0), ("reader", -1)]:
            self.assertEqual(self.client.post(url, {
                "recipient": name, "amount": amount,
            }).status_code, 302)
        for amount in (11, 1):
            page = self.client.post(url, {
                "recipient": "reader", "amount": amount, "note": "<private>",
            })
            token = page.context["confirm"]
            self.client.post(url, {"confirm": token + "a"})
            for _ in range(2):
                self.client.post(url, {"confirm": token})
        self.assertEqual(leaves.balance(self.sender), 9)
        self.assertEqual(leaves.balance(self.reader), 1)
        self.client.force_login(self.reader)
        page = self.client.get(reverse("wallet"))
        self.assertContains(page, "&lt;private&gt;")
        self.assertContains(page, "artist")
        self.assertNotContains(self.client.get(reverse("treasury")), "private")

    def test_guest_share(self):
        pk = self.item.pk
        detail = reverse("detail", args=[pk])
        url = reverse("leaf_share", args=[pk])
        token = self.client.get(detail).context["share_url"].split("=")[1]
        self.client.post(reverse("logout"))
        self.client.post(url, {"token": token})
        guest = Client(enforce_csrf_checks=True)
        page = guest.get(detail, {"share": token})
        self.assertContains(page, 'id="confirm-share"')
        self.assertEqual(guest.post(url, {"token": token}).status_code, 403)
        data = {
            "token": token, "csrfmiddlewaretoken": page.context["csrf_token"],
        }
        guest.post(url, data, HTTP_USER_AGENT="TelegramBot (like TwitterBot)")
        self.assertEqual(leaves.balance(self.sender), 0)
        guest.post(url, data)
        guest.post(url, data)
        self.assertEqual(leaves.balance(self.sender), 100)

    def test_share(self):
        pk = self.item.pk
        url = reverse("leaf_share", args=[pk])
        detail = reverse("detail", args=[pk])
        token = self.client.get(detail).context["share_url"].split("=")[1]
        self.client.post(url, {"token": token})
        self.assertEqual(leaves.balance(self.sender), 0)
        self.client.force_login(self.reader)
        page = self.client.get(detail, {"share": token})
        self.assertContains(page, 'id="confirm-share"')
        self.client.post(url, {"token": token + "x"})
        self.assertEqual(leaves.balance(self.sender), 0)
        self.client.post(url, {"token": token})
        other = Cartoon.objects.create(title="Поле")

        def visit(item):
            link = rewards.share_url(self.sender, item.pk, detail)
            self.client.post(reverse("leaf_share", args=[item.pk]), {
                "token": link.split("=")[1],
            })

        visit(other)
        self.assertEqual(leaves.balance(self.sender), 100)
        tomorrow = timezone.now() + timedelta(days=1)
        with patch("cartoons.rewards.timezone.now", return_value=tomorrow):
            visit(self.item)
            self.assertEqual(leaves.balance(self.sender), 100)
            visit(other)
            self.assertEqual(leaves.balance(self.sender), 200)

    def test_free_medal(self):
        from cartoons.models import UserPreference

        UserPreference.objects.update_or_create(
            user=self.reader,
            defaults={
                "fan_manual_until": timezone.localdate() + timedelta(days=1),
            },
        )
        self.client.force_login(self.reader)
        url = reverse("give_medal", args=[self.item.pk])
        self.client.post(url, {"price": 0})
        self.assertEqual(leaves.balance(self.reader), 0)
        self.assertContains(self.client.get(reverse("treasury")),
                            "Бесплатная выдача медали")

    def test_medal_history(self):
        leaves.transfer(self.reader, 1000, "award", "Приз")
        self.client.force_login(self.reader)
        pk = self.item.pk
        self.client.post(reverse("give_medal", args=[pk]), {"price": 1000})
        self.client.force_login(self.sender)
        medal = Medal.objects.get()
        self.client.post(reverse("redeem_medal", args=[pk, medal.pk]))
        page = self.client.get(reverse("treasury"))
        for text in ("Выдача медали", "Обмен медали на листики",
                     "reader", "artist", "Лес", "medal.png"):
            self.assertContains(page, text)

    def test_weekly(self):
        Cartoon.objects.create(author=self.sender, title="Поле")
        now = timezone.now()
        WeeklyClock.objects.update_or_create(pk=1, defaults={"checked": now})
        for hours, amount in [(23, 0), (24, 200), (49, 400), (50, 400)]:
            with patch("cartoons.weekly.timezone.now",
                       return_value=now + timedelta(hours=hours)):
                weekly.settle()
                self.assertEqual(leaves.balance(self.sender), amount)

    def test_deleted_after_earning(self):
        now = timezone.now()
        WeeklyClock.objects.update_or_create(pk=1, defaults={"checked": now})
        with patch("django.utils.timezone.now",
                   return_value=now + timedelta(hours=25)):
            self.item.delete()
            weekly.settle()
        self.assertEqual(leaves.balance(self.sender), 100)
        self.assertContains(self.client.get(reverse("treasury")), "Лес")

    def test_short_exit_between_runs(self):
        for i in range(10):
            Cartoon.objects.create(title=str(i))
        like = CartoonLike.objects.create(cartoon=self.item, user=self.reader)
        now = timezone.now()
        WeeklyClock.objects.update_or_create(pk=1, defaults={"checked": now})
        with patch("django.utils.timezone.now",
                   return_value=now + timedelta(hours=12)):
            like.delete()
        with patch("django.utils.timezone.now",
                   return_value=now + timedelta(hours=12, seconds=1)):
            CartoonLike.objects.create(cartoon=self.item, user=self.reader)
        for hours, amount in [(36, 0), (37, 100), (200, 700)]:
            with patch("django.utils.timezone.now",
                       return_value=now + timedelta(hours=hours)):
                weekly.settle()
                self.assertEqual(leaves.balance(self.sender), amount)
